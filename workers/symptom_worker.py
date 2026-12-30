import asyncio
import json
import logging
import re
import uuid

from AI.emergency import EMERGENCY_MESSAGE
from AI.intent import classify_intent
from bson import ObjectId
from database.connection import ensure_indexes, patients_collection
from database.redis_connection import redis_client
from model.doctor_model import find_assessment_doctors
from model.symptom_model import create_queued_symptom
from pymongo.errors import PyMongoError
from redis.exceptions import ResponseError, RedisError

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("symptom-worker")
QUEUE = "mediguide:symptom-jobs"
GROUP = "symptom-workers"
MAX_ATTEMPTS = 3
CLAIM_IDLE_MS = 300_000


def _next_message(consumer: str) -> tuple[str, dict[str, str]] | None:
    claimed = redis_client.xautoclaim(
        QUEUE,
        GROUP,
        consumer,
        min_idle_time=CLAIM_IDLE_MS,
        start_id="0-0",
        count=1,
    )
    if claimed[1]:
        return claimed[1][0]
    batches = redis_client.xreadgroup(
        GROUP,
        consumer,
        {QUEUE: ">"},
        count=1,
        block=5000,
    )
    if not batches:
        return None
    return batches[0][1][0]


async def process_job(job: dict[str, str]) -> dict:
    if not ObjectId.is_valid(job.get("patient_id", "")):
        raise ValueError("Invalid patient ID in queued job")
    location = job.get("location", "")
    if not isinstance(location, str):
        raise ValueError("Invalid location in queued job")
    if patients_collection.find_one({"_id": ObjectId(job["patient_id"])}, {"_id": 1}) is None:
        raise ValueError("Patient account no longer exists")

    classification = await classify_intent(job["symtoms"], job["duration"])
    if patients_collection.find_one({"_id": ObjectId(job["patient_id"])}, {"_id": 1}) is None:
        raise ValueError("Patient account no longer exists")
    doctors = find_assessment_doctors(
        classification.specialty,
        location,
        classification.is_medical,
        classification.is_emergency,
    )
    symptom_data = {
        "patient_id": job["patient_id"],
        "symtoms": job["symtoms"],
        "duration": job["duration"],
        "classification": classification.category,
        "is_medical": classification.is_medical,
        "is_emergency": classification.is_emergency,
        "urgency": classification.urgency,
        "suggested_specialty": classification.specialty,
    }
    symptom_id = create_queued_symptom(symptom_data, job["job_id"])

    result = {
        "message": "Patient symptoms registered successfully",
        "patient_id": job["patient_id"],
        "symptom_id": symptom_id,
        "classification": {
            "category": classification.category,
            "is_medical": classification.is_medical,
            "is_emergency": classification.is_emergency,
            "urgency": classification.urgency,
            "specialty": classification.specialty,
            "understood_concern": classification.understood_concern,
            "missing_information": classification.missing_information,
        },
    }

    if location and classification.is_medical:
        result["nearby_doctors"] = doctors
    if classification.is_emergency:
        result["emergency"] = {
            "alert": EMERGENCY_MESSAGE,
            "doctors": doctors,
        }
    return result


async def run() -> None:
    if redis_client is None:
        raise RuntimeError("Redis is unavailable")

    ensure_indexes()
    try:
        redis_client.xgroup_create(QUEUE, GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    consumer = f"{uuid.uuid4().hex}"
    logger.info("Waiting for symptom assessment jobs as %s", consumer)
    while True:
        item = await asyncio.to_thread(_next_message, consumer)
        if item is None:
            continue

        message_id, fields = item
        job_id = None
        try:
            job = json.loads(fields["job"])
            if not isinstance(job, dict):
                raise ValueError("Queued job payload must be an object")
            queued_job_id = job.get("job_id")
            if not isinstance(queued_job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", queued_job_id):
                raise ValueError("Queued job is missing its identifier")
            job_id = queued_job_id
            job_state = redis_client.hgetall(f"mediguide:job:{job_id}")
            if not job_state or job_state.get("patient_id") != job.get("patient_id"):
                logger.error("Discarding queued job with missing or mismatched ownership state")
                redis_client.xadd(
                    f"{QUEUE}:dead",
                    {"source_id": message_id, "error": "Job state missing or owner mismatch"},
                    maxlen=1000,
                    approximate=True,
                )
                redis_client.xack(QUEUE, GROUP, message_id)
                redis_client.xdel(QUEUE, message_id)
                continue
            redis_client.hset(f"mediguide:job:{job_id}", "status", "processing")
            result = await process_job(job)
            pipe = redis_client.pipeline()
            pipe.hset(
                f"mediguide:job:{job_id}",
                mapping={"status": "completed", "result": json.dumps(result)},
            )
            pipe.expire(f"mediguide:job:{job_id}", 86400)
            pipe.xack(QUEUE, GROUP, message_id)
            pipe.xdel(QUEUE, message_id)
            pipe.execute()
        except (ValueError, KeyError, RuntimeError, PyMongoError, RedisError) as exc:
            logger.exception("Unable to process symptom job")
            if job_id is None:
                redis_client.xadd(
                    f"{QUEUE}:dead",
                    {"source_id": message_id, "error": str(exc)[:500]},
                    maxlen=1000,
                    approximate=True,
                )
                redis_client.xack(QUEUE, GROUP, message_id)
                redis_client.xdel(QUEUE, message_id)
                continue

            attempts = int(redis_client.hget(f"mediguide:job:{job_id}", "attempts") or 0) + 1
            pipe = redis_client.pipeline()
            if attempts < MAX_ATTEMPTS:
                job["attempts"] = attempts
                pipe.hset(
                    f"mediguide:job:{job_id}",
                    mapping={"status": "queued", "attempts": attempts},
                )
                pipe.xadd(
                    QUEUE,
                    {"job": json.dumps(job)},
                )
            else:
                pipe.hset(
                    f"mediguide:job:{job_id}",
                    mapping={
                        "status": "failed",
                        "attempts": attempts,
                        "result": json.dumps({
                            "detail": "Symptom assessment could not be completed",
                        }),
                    },
                )
                pipe.expire(f"mediguide:job:{job_id}", 86400)
                pipe.xadd(
                    f"{QUEUE}:dead",
                    {"job_id": job_id, "error": str(exc)[:500]},
                    maxlen=1000,
                    approximate=True,
                )
            pipe.xack(QUEUE, GROUP, message_id)
            pipe.xdel(QUEUE, message_id)
            pipe.execute()


if __name__ == "__main__":
    asyncio.run(run())
