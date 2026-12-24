import asyncio
import json
import logging

from AI.emergency import EMERGENCY_MESSAGE
from AI.intent import classify_intent
from database.redis_connection import redis_client
from model.doctor_model import find_emergency_doctors
from model.symptom_model import create_symptom

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("symptom-worker")
QUEUE = "mediguide:symptom-jobs"


async def process_job(job: dict) -> dict:
    classification = await classify_intent(job["symtoms"], job["duration"])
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
    symptom_id = create_symptom(symptom_data)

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

    if classification.is_emergency:
        result["emergency"] = {
            "alert": EMERGENCY_MESSAGE,
            "doctors": find_emergency_doctors(classification.specialty),
        }
    return result


async def run() -> None:
    if redis_client is None:
        raise RuntimeError("Redis is unavailable")

    logger.info("Waiting for symptom assessment jobs...")
    while True:
        item = await asyncio.to_thread(redis_client.brpop, QUEUE, 5)
        if item is None:
            continue

        _, raw_job = item
        try:
            job = json.loads(raw_job)
            job_id = job["job_id"]
            redis_client.hset(f"mediguide:job:{job_id}", "status", "processing")
            result = await process_job(job)
            redis_client.hset(
                f"mediguide:job:{job_id}",
                mapping={"status": "completed", "result": json.dumps(result)},
            )
            redis_client.expire(f"mediguide:job:{job_id}", 3600)
        except Exception:
            logger.exception("Unable to process symptom job")
            if "job_id" in locals():
                redis_client.hset(
                    f"mediguide:job:{job_id}",
                    mapping={"status": "failed", "result": json.dumps({
                        "detail": "Symptom assessment could not be completed",
                    })},
                )
                redis_client.expire(f"mediguide:job:{job_id}", 3600)


if __name__ == "__main__":
    asyncio.run(run())
