import hashlib
import logging
import secrets

from bson import ObjectId
from fastapi import APIRouter, Header, HTTPException
from pymongo.errors import PyMongoError

from SCHEMA.auth_schema import assistant_request, login_request
from SCHEMA.pcreate_schema import pcreate, pupdate
from database.connection import ensure_indexes, patients_collection, symptoms_collection
from services.auth_service import (
    create_session,
    invalidate_patient_cache,
    require_session,
    revoke_patient_sessions,
    revoke_session,
)
from services.ai_service import AIServiceError, generate_response

logger = logging.getLogger(__name__)
path = APIRouter()
PBKDF2_ITERATIONS = 600_000


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()


def _encoded_password(password: str, salt: str) -> str:
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${_hash_password(password, salt)}"


def _verify_password(password: str, patient: dict) -> bool:
    stored = patient.get("password_hash")
    salt = patient.get("password_salt")
    if not isinstance(stored, str) or not isinstance(salt, str):
        return False

    if "$" in stored:
        parts = stored.split("$")
        if len(parts) != 3:
            return False
        algorithm, iterations, digest = parts
        if algorithm != "pbkdf2_sha256":
            return False
        try:
            iteration_count = int(iterations)
        except ValueError:
            return False
        if iteration_count < 1 or iteration_count > PBKDF2_ITERATIONS:
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            iteration_count,
        ).hex()
        return secrets.compare_digest(candidate, digest)

    candidate = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        120_000,
    ).hex()
    return secrets.compare_digest(candidate, stored)


@path.post("/auth/register")
def register(patient: pcreate):
    try:
        ensure_indexes()
    except PyMongoError as exc:
        logger.exception("Unable to verify patient registration indexes")
        raise HTTPException(status_code=503, detail="Patient service is temporarily unavailable") from exc

    patient_data = patient.model_dump()
    password = patient_data.pop("password")
    salt = secrets.token_hex(16)
    patient_data["password_salt"] = salt
    patient_data["password_hash"] = _encoded_password(password, salt)

    try:
        result = patients_collection.insert_one(patient_data)
    except PyMongoError as exc:
        if getattr(exc, "code", None) == 11000:
            raise HTTPException(status_code=409, detail="A patient account already exists for this phone number") from exc
        logger.exception("Unable to register patient")
        raise HTTPException(status_code=503, detail="Patient service is temporarily unavailable") from exc

    patient_id = str(result.inserted_id)
    token = create_session(patient_id)
    patient_data["_id"] = patient_id
    patient_data.pop("password_salt", None)
    patient_data.pop("password_hash", None)
    return {"message": "Patient registered successfully", "patient_id": patient_id, "token": token, "patient": patient_data}


@path.post("/auth/login")
def login(credentials: login_request):
    try:
        ensure_indexes()
        patient = patients_collection.find_one({"phone": credentials.phone})
    except PyMongoError as exc:
        logger.exception("Unable to find patient for login")
        raise HTTPException(status_code=503, detail="Authentication service is unavailable") from exc
    if patient is None:
        raise HTTPException(status_code=401, detail="Invalid phone number or password")

    if not _verify_password(credentials.password, patient):
        raise HTTPException(status_code=401, detail="Invalid phone number or password")

    stored = patient.get("password_hash")
    needs_hash_upgrade = not isinstance(stored, str) or not stored.startswith(
        f"pbkdf2_sha256${PBKDF2_ITERATIONS}$"
    )
    if needs_hash_upgrade:
        try:
            salt = patient["password_salt"]
            patients_collection.update_one(
                {"_id": patient["_id"]},
                {"$set": {"password_hash": _encoded_password(credentials.password, salt)}},
            )
        except PyMongoError:
            logger.warning("Could not upgrade legacy password hash")

    patient_id = str(patient["_id"])
    token = create_session(patient_id)
    patient["_id"] = patient_id
    patient.pop("password_salt", None)
    patient.pop("password_hash", None)
    return {"message": "Login successful", "patient_id": patient_id, "token": token, "patient": patient}


@path.get("/auth/me")
def current_patient(authorization: str | None = Header(default=None)):
    patient = require_session(authorization)
    return {"patient": patient}


@path.post("/auth/logout")
def logout(authorization: str | None = Header(default=None)):
    require_session(authorization)
    token = authorization.removeprefix("Bearer ").strip()
    revoke_session(token)
    return {"message": "Logged out"}


@path.post("/assistant/chat")
async def assistant_chat(request: assistant_request, authorization: str | None = Header(default=None)):
    patient = require_session(authorization)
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
def get_patient(patient_id: str, authorization: str | None = Header(default=None)):
    current = require_session(authorization)
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")
    patient_id = str(ObjectId(patient_id))
    if current["_id"] != patient_id:
        raise HTTPException(status_code=403, detail="You can only access your own patient profile")

    try:
        patient = patients_collection.find_one(
            {"_id": ObjectId(patient_id)},
            {"password_hash": 0, "password_salt": 0},
        )
    except PyMongoError as exc:
        logger.exception("Unable to retrieve patient profile")
        raise HTTPException(
            status_code=503,
            detail="Patient service is temporarily unavailable",
        ) from exc

    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")

    patient["_id"] = str(patient["_id"])
    patient.pop("password_hash", None)
    patient.pop("password_salt", None)
    return patient


@path.post("/create")
def create(patient: pcreate):
    return register(patient)


@path.patch("/profile/{patient_id}")
def update_patient(
    patient_id: str,
    patient: pupdate,
    authorization: str | None = Header(default=None),
):
    current = require_session(authorization)
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")
    patient_id = str(ObjectId(patient_id))
    if current["_id"] != patient_id:
        raise HTTPException(status_code=403, detail="You can only update your own patient profile")

    updated_data = patient.model_dump(exclude_unset=True)
    try:
        ensure_indexes()
        result = patients_collection.update_one(
            {"_id": ObjectId(patient_id)},
            {"$set": updated_data},
        )
    except PyMongoError as exc:
        if getattr(exc, "code", None) == 11000:
            raise HTTPException(status_code=409, detail="That phone number is already in use") from exc
        logger.exception("Unable to update patient profile")
        raise HTTPException(
            status_code=503,
            detail="Patient service is temporarily unavailable",
        ) from exc

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Patient not found")

    invalidate_patient_cache(patient_id)
    return {
        "message": "Patient updated successfully",
        "updated_data": updated_data,
    }


@path.delete("/delete/{patient_id}")
def delete_patient(patient_id: str, authorization: str | None = Header(default=None)):
    current = require_session(authorization)
    if not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=400, detail="Invalid patient ID")
    patient_id = str(ObjectId(patient_id))
    if current["_id"] != patient_id:
        raise HTTPException(status_code=403, detail="You can only delete your own patient profile")

    try:
        revoke_patient_sessions(patient_id)
        symptoms_collection.delete_many({"patient_id": patient_id})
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
