
import logging
import json
import re
import uuid

from bson import ObjectId
from fastapi import APIRouter, Header, HTTPException
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from SCHEMA.symptom_schema import symtomsinfo
from model.symptom_model import create_symptom, get_patient_symptoms
from AI.intent import classify_intent
from AI.emergency import EMERGENCY_MESSAGE
from model.doctor_model import find_assessment_doctors
from database.redis_connection import redis_client
from services.auth_service import require_session

logger = logging.getLogger(__name__)
path2 = APIRouter()
JOB_TTL_SECONDS = 24 * 60 * 60


@path2.post("/symptoms/queue")
async def queue_symptom_assessment(
    symptoms: symtomsinfo,
    authorization: str | None = Header(default=None),
):
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis queue is unavailable")

    patient = require_session(authorization)
    if str(ObjectId(symptoms.patient_id)) != patient["_id"]:
        raise HTTPException(status_code=403, detail="You can only submit symptoms for your own account")

    job_id = uuid.uuid4().hex
    job = {
        "job_id": job_id,
        "patient_id": patient["_id"],
        "symtoms": symptoms.symtoms,
        "duration": symptoms.duration,
        "location": symptoms.location or "",
    }

    try:
        pipe = redis_client.pipeline()
        pipe.hset(
            f"mediguide:job:{job_id}",
            mapping={
                "patient_id": patient["_id"],
                "status": "queued",
                "result": "",
                "attempts": 0,
            },
        )
        pipe.expire(f"mediguide:job:{job_id}", JOB_TTL_SECONDS)
        pipe.xadd("mediguide:symptom-jobs", {"job": json.dumps(job)})
        pipe.execute()
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Could not queue symptom assessment") from exc

    return {"job_id": job_id, "status": "queued"}


@path2.get("/symptoms/jobs/{job_id}")
def get_symptom_job(job_id: str, authorization: str | None = Header(default=None)):
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis queue is unavailable")
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Symptom job not found")
    patient = require_session(authorization)

    try:
        job = redis_client.hgetall(f"mediguide:job:{job_id}")
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Could not retrieve symptom job") from exc

    if not job or job.get("patient_id") != patient["_id"]:
        raise HTTPException(status_code=404, detail="Symptom job not found")

    result = job.get("result")
    return {
        "job_id": job_id,
        "status": job.get("status", "unknown"),
        "result": json.loads(result) if result else None,
    }


@path2.post("/symptoms/submit")
async def submit_symptoms(
    symptoms: symtomsinfo,
    authorization: str | None = Header(default=None),
):
    location = symptoms.location or ""
    symptom_data = symptoms.model_dump(exclude={"location"})
    patient = require_session(authorization)
    if str(ObjectId(symptom_data["patient_id"])) != patient["_id"]:
        raise HTTPException(status_code=403, detail="You can only submit symptoms for your own account")
    symptom_data["patient_id"] = patient["_id"]

    classification = await classify_intent(
        symptom_data["symtoms"],
        symptom_data["duration"],
    )
    try:
        doctors = find_assessment_doctors(
            classification.specialty,
            location,
            classification.is_medical,
            classification.is_emergency,
        )
    except PyMongoError as exc:
        logger.exception("Unable to retrieve doctors for symptom assessment")
        raise HTTPException(
            status_code=503,
            detail="Doctor search is temporarily unavailable",
        ) from exc

    symptom_data.update({
        "classification": classification.category,
        "is_medical": classification.is_medical,
        "is_emergency": classification.is_emergency,
        "urgency": classification.urgency,
        "suggested_specialty": classification.specialty,
    })

    try:
        symptom_id = create_symptom(symptom_data)
    except PyMongoError as exc:
        logger.exception("Unable to register patient symptoms")
        raise HTTPException(
            status_code=503,
            detail="Symptom service is temporarily unavailable",
        ) from exc

    response = {
        "message": "Patient symptoms registered successfully",
        "patient_id": symptom_data["patient_id"],
        "symptom_id": symptom_id,
        "symptoms": symptom_data,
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
        response["nearby_doctors"] = doctors
    if classification.is_emergency:
        response["emergency"] = {
            "alert": EMERGENCY_MESSAGE,
            "doctors": doctors,
        }

    return response


@path2.get("/retrieve")
def get_symptom_history(
    patient_id: str,
    authorization: str | None = Header(default=None),
):
    patient = require_session(authorization)
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")
    patient_id = str(ObjectId(patient_id))
    if patient_id != patient["_id"]:
        raise HTTPException(status_code=403, detail="You can only access your own symptom history")

    try:
        history = get_patient_symptoms(patient_id)
    except PyMongoError as exc:
        logger.exception("Unable to retrieve patient symptom history")
        raise HTTPException(
            status_code=503,
            detail="Symptom service is temporarily unavailable",
        ) from exc

    return {
        "patient_id": patient_id,
        "total_records": len(history),
        "symptoms_history": history,
    }
