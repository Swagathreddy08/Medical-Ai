
import logging
import os
import uuid
import json
from dotenv import load_dotenv
load_dotenv()
from bson import ObjectId
from fastapi import APIRouter, HTTPException
from pymongo.errors import PyMongoError

from SCHEMA.symptom_schema import symtomsinfo
from database.connection import patients_collection
from model.symptom_model import create_symptom, get_patient_symptoms
from AI.intent import classify_intent
from AI.emergency import EMERGENCY_MESSAGE
from model.doctor_model import find_emergency_doctors
from database.redis_connection import redis_client

logger = logging.getLogger(__name__)
path2 = APIRouter()


def _require_patient(patient_id: str) -> None:
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")

    try:
        patient = patients_collection.find_one(
            {"_id": ObjectId(patient_id)},
            {"_id": 1},
        )
    except PyMongoError as exc:
        logger.exception("Unable to look up patient")
        raise HTTPException(
            status_code=503,
            detail="Symptom service is temporarily unavailable",
        ) from exc

    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

@path2.get("/test-gemini")
def trial():
    
    from google import genai
    from google.genai import errors
    key = os.getenv("API_KEY")

    if not key:
        print("API KEY NOT FOUND")
    else:
        print("API KEY FOUND")

        try:
            client = genai.Client(api_key=key)

            response = client.models.generate_content(
    model="gemini-3.8-flash",
    contents="Reply with Hello MediGuide AI"
)
            print("GEMINI RESPONSE:")
            print(response)

        except Exception as e:
            print("ERROR TYPE:", type(e).__name__)
            print("ERROR MESSAGE:", str(e))

@path2.post("/symptoms/queue")
async def queue_symptom_assessment(symptoms: symtomsinfo):
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis queue is unavailable")

    _require_patient(symptoms.patient_id)
    job_id = uuid.uuid4().hex
    job = {
        "job_id": job_id,
        "patient_id": symptoms.patient_id,
        "symtoms": symptoms.symtoms,
        "duration": symptoms.duration,
    }

    try:
        redis_client.hset(
            f"mediguide:job:{job_id}",
            mapping={"status": "queued", "result": ""},
        )
        redis_client.expire(f"mediguide:job:{job_id}", 3600)
        redis_client.lpush("mediguide:symptom-jobs", json.dumps(job))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not queue symptom assessment") from exc

    return {"job_id": job_id, "status": "queued"}


@path2.get("/symptoms/jobs/{job_id}")
def get_symptom_job(job_id: str):
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis queue is unavailable")

    try:
        job = redis_client.hgetall(f"mediguide:job:{job_id}")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not retrieve symptom job") from exc

    if not job:
        raise HTTPException(status_code=404, detail="Symptom job not found")

    result = job.get("result")
    return {
        "job_id": job_id,
        "status": job.get("status", "unknown"),
        "result": json.loads(result) if result else None,
    }


@path2.post("/symptoms/submit")
async def submit_symptoms(symptoms: symtomsinfo):
    symptom_data = symptoms.model_dump()
    _require_patient(symptom_data["patient_id"])

    classification = await classify_intent(
        symptom_data["symtoms"],
        symptom_data["duration"],
    )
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

    if classification.is_emergency:
        try:
            doctors = find_emergency_doctors(classification.specialty)
        except PyMongoError:
            logger.exception("Unable to retrieve emergency doctors")
            doctors = []

        response["emergency"] = {
            "alert": EMERGENCY_MESSAGE,
            "doctors": doctors,
        }

    return response


@path2.get("/retrieve")
def get_symptom_history(patient_id: str):
    _require_patient(patient_id)

    try:
        history = get_patient_symptoms(patient_id)
    except PyMongoError as exc:
        logger.exception("Unable to retrieve patient symptom history")
        raise HTTPException(
            status_code=503,
            detail="Symptom service is temporarily unavailable",
        ) from exc

    if not history:
        raise HTTPException(
            status_code=404,
            detail="No previous symptoms found"
        )

    return {
        "patient_id": patient_id,
        "total_records": len(history),
        "symptoms_history": history,
    }
