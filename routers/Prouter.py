import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import APIRouter, Header, HTTPException
from pymongo.errors import PyMongoError

from SCHEMA.pcreate_schema import pcreate, pupdate
from SCHEMA.auth_schema import assistant_request, login_request
from database.connection import patients_collection, sessions_collection
from database.redis_connection import redis_client
from services.ai_service import AIServiceError, generate_response

logger = logging.getLogger(__name__)
path = APIRouter()


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        120_000,
    ).hex()


def _create_session(patient_id: str) -> str:
    token = secrets.token_urlsafe(32)
    try:
        if redis_client is not None:
            redis_client.setex(
                f"mediguide:session:{token}",
                timedelta(days=7),
                patient_id,
            )
        else:
            sessions_collection.insert_one({
                "token": token,
                "patient_id": patient_id,
                "created_at": datetime.now(timezone.utc),
                "expires_at": datetime.now(timezone.utc) + timedelta(days=7),
            })
    except Exception:
        sessions_collection.insert_one({
            "token": token,
            "patient_id": patient_id,
            "created_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(days=7),
        })
    return token


def _require_session(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Login required")

    token = authorization.removeprefix("Bearer ").strip()
    try:
        if redis_client is not None:
            patient_id = redis_client.get(f"mediguide:session:{token}")
            if not patient_id:
                raise HTTPException(status_code=401, detail="Session expired or invalid")
        else:
            session = sessions_collection.find_one({
                "token": token,
                "expires_at": {"$gt": datetime.now(timezone.utc)},
            })
            if session is None:
                raise HTTPException(status_code=401, detail="Session expired or invalid")
            patient_id = session["patient_id"]
    except PyMongoError as exc:
        logger.exception("Unable to validate login session")
        raise HTTPException(status_code=503, detail="Authentication service is unavailable") from exc
    except HTTPException:
        raise
    except Exception:
        session = sessions_collection.find_one({
            "token": token,
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        })
        if session is None:
            raise HTTPException(status_code=401, detail="Session expired or invalid")
        patient_id = session["patient_id"]
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    patient = None
    cache_key = f"mediguide:patient:{patient_id}"
    try:
        if redis_client is not None:
            cached = redis_client.get(cache_key)
            if cached:
                patient = json.loads(cached)
    except Exception:
        patient = None

    if patient is None:
        patient = patients_collection.find_one({"_id": ObjectId(patient_id)})

    if patient is None:
        raise HTTPException(status_code=401, detail="Patient account not found")

    patient["_id"] = str(patient["_id"])
    patient.pop("password_hash", None)
    patient.pop("password_salt", None)
    try:
        if redis_client is not None:
            redis_client.setex(cache_key, 300, json.dumps(patient))
    except Exception:
        pass
    return patient


@path.post("/auth/register")
def register(patient: pcreate):
    if patients_collection.find_one({"phone": patient.phone}):
        raise HTTPException(status_code=409, detail="A patient account already exists for this phone number")

    patient_data = patient.model_dump()
    password = patient_data.pop("password")
    salt = secrets.token_hex(16)
    patient_data["password_salt"] = salt
    patient_data["password_hash"] = _hash_password(password, salt)

    try:
        result = patients_collection.insert_one(patient_data)
    except PyMongoError as exc:
        logger.exception("Unable to register patient")
        raise HTTPException(status_code=503, detail="Patient service is temporarily unavailable") from exc

    patient_id = str(result.inserted_id)
    token = _create_session(patient_id)
    patient_data["_id"] = patient_id
    patient_data.pop("password_salt", None)
    patient_data.pop("password_hash", None)
    return {"message": "Patient registered successfully", "patient_id": patient_id, "token": token, "patient": patient_data}


@path.post("/auth/login")
def login(credentials: login_request):
    patient = patients_collection.find_one({"phone": credentials.phone})
    if patient is None:
        raise HTTPException(status_code=401, detail="Invalid phone number or password")

    salt = patient.get("password_salt")
    expected = patient.get("password_hash")
    if not salt or not expected or not secrets.compare_digest(_hash_password(credentials.password, salt), expected):
        raise HTTPException(status_code=401, detail="Invalid phone number or password")

    patient_id = str(patient["_id"])
    token = _create_session(patient_id)
    patient["_id"] = patient_id
    patient.pop("password_salt", None)
    patient.pop("password_hash", None)
    return {"message": "Login successful", "patient_id": patient_id, "token": token, "patient": patient}


@path.get("/auth/me")
def current_patient(authorization: str | None = Header(default=None)):
    patient = _require_session(authorization)
    return {"patient": patient}


@path.post("/auth/logout")
def logout(authorization: str | None = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        try:
            if redis_client is not None:
                redis_client.delete(f"mediguide:session:{token}")
        except Exception:
            pass
        sessions_collection.delete_many({"token": token})
    return {"message": "Logged out"}


@path.post("/assistant/chat")
async def assistant_chat(request: assistant_request, authorization: str | None = Header(default=None)):
    patient = _require_session(authorization)
    system_prompt = (
        "You are MediGuide AI, a respectful healthcare information assistant. "
        "Provide general, safe health information and next steps. Do not diagnose "
        "or prescribe medication. If symptoms suggest an emergency, advise immediate "
        "professional or emergency help. Keep answers concise."
    )
    try:
        answer = await generate_response(
            system_prompt,
            f"Patient name: {patient.get('name', 'Patient')}\nQuestion: {request.message}",
        )
    except AIServiceError:
        answer = (
            "I could not reach the local AI service. "
            "Please try again, or contact a healthcare professional for urgent concerns."
        )
    return {"answer": answer}


@path.get("/profile/{patient_id}")
def get_patient(patient_id: str):
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")

    try:
        patient = patients_collection.find_one({"_id": ObjectId(patient_id)})
    except PyMongoError as exc:
        logger.exception("Unable to retrieve patient profile")
        raise HTTPException(
            status_code=503,
            detail="Patient service is temporarily unavailable",
        ) from exc

    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

    patient["_id"] = str(patient["_id"])
    return patient


@path.post("/create")
def create(patient: pcreate):
    patient_data = patient.model_dump()
    try:
        result = patients_collection.insert_one(patient_data)
    except PyMongoError as exc:
        logger.exception("Unable to register patient")
        raise HTTPException(
            status_code=503, 
            detail="Patient service is temporarily unavailable",
        ) from exc

    return {
        "message": "Patient registered successfully",
        "patient_id": str(result.inserted_id),
        "patient": patient_data,
    }


@path.patch("/profile/{patient_id}")
def update_patient(patient_id: str, patient: pupdate):
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")

    updated_data = patient.model_dump(exclude_unset=True)
    try:
        result = patients_collection.update_one(
            {"_id": ObjectId(patient_id)},
            {"$set": updated_data},
        )
    except PyMongoError as exc:
        logger.exception("Unable to update patient profile")
        raise HTTPException(
            status_code=503,
            detail="Patient service is temporarily unavailable",
        ) from exc

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Patient not found")

    return {
        "message": "Patient updated successfully",
        "updated_data": updated_data,
    }


@path.delete("/delete/{patient_id}")
def delete_patient(patient_id: str):
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")

    try:
        result = patients_collection.delete_one({"_id": ObjectId(patient_id)})
    except PyMongoError as exc:
        logger.exception("Unable to delete patient")
        raise HTTPException(
            status_code=503,
            detail="Patient service is temporarily unavailable",
        ) from exc

    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Patient not found")

    return {
        "message": "Patient deleted successfully",
        "patient_id": patient_id,
    }
