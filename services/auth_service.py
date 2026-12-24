import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from database.connection import patients_collection, sessions_collection
from database.redis_connection import redis_client

logger = logging.getLogger(__name__)
SESSION_TTL = timedelta(days=7)


def create_session(patient_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    try:
        sessions_collection.insert_one({
            "token": token,
            "patient_id": patient_id,
            "created_at": now,
            "expires_at": now + SESSION_TTL,
        })
    except PyMongoError as exc:
        logger.exception("Unable to create login session")
        raise HTTPException(status_code=503, detail="Authentication service is unavailable") from exc

    if redis_client is not None:
        try:
            pipe = redis_client.pipeline()
            pipe.setex(f"mediguide:session:{token}", SESSION_TTL, patient_id)
            pipe.sadd(f"mediguide:patient-sessions:{patient_id}", token)
            pipe.expire(f"mediguide:patient-sessions:{patient_id}", SESSION_TTL)
            pipe.execute()
        except RedisError:
            logger.warning("Redis session cache unavailable; MongoDB session remains active")
    return token


def require_session(authorization: str | None) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Login required")

    token = authorization.removeprefix("Bearer ").strip()
    if not token or len(token) > 256:
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    try:
        session = sessions_collection.find_one({
            "token": token,
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        })
    except PyMongoError as exc:
        logger.exception("Unable to validate login session")
        raise HTTPException(status_code=503, detail="Authentication service is unavailable") from exc

    if session is None:
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    patient_id = session.get("patient_id")
    if not isinstance(patient_id, str) or not ObjectId.is_valid(patient_id):
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    patient = None
    cache_key = f"mediguide:patient:{patient_id}"
    if redis_client is not None:
        try:
            cached = redis_client.get(cache_key)
            if cached:
                patient = json.loads(cached)
                if not isinstance(patient, dict) or patient.get("_id") != patient_id:
                    patient = None
        except (RedisError, json.JSONDecodeError):
            logger.warning("Redis patient cache unavailable or invalid; loading from MongoDB")

    if patient is None:
        try:
            patient = patients_collection.find_one({"_id": ObjectId(patient_id)})
        except PyMongoError as exc:
            logger.exception("Unable to retrieve authenticated patient")
            raise HTTPException(status_code=503, detail="Patient service is temporarily unavailable") from exc

        if patient is None:
            raise HTTPException(status_code=401, detail="Patient account not found")
        patient["_id"] = str(patient["_id"])
        patient.pop("password_hash", None)
        patient.pop("password_salt", None)
        if redis_client is not None:
            try:
                redis_client.setex(cache_key, 300, json.dumps(patient))
            except RedisError:
                logger.warning("Unable to cache patient profile in Redis")

    patient.pop("password_hash", None)
    patient.pop("password_salt", None)
    patient["_id"] = patient_id
    return patient


def revoke_patient_sessions(patient_id: str) -> None:
    try:
        sessions_collection.delete_many({"patient_id": patient_id})
    except PyMongoError as exc:
        logger.exception("Unable to revoke patient sessions")
        raise HTTPException(status_code=503, detail="Authentication service is unavailable") from exc

    if redis_client is not None:
        try:
            redis_client.delete(f"mediguide:patient:{patient_id}")
            tokens = redis_client.smembers(f"mediguide:patient-sessions:{patient_id}")
            keys_to_delete = [
                f"mediguide:session:{token}" for token in tokens
            ]
            keys_to_delete.append(f"mediguide:patient-sessions:{patient_id}")
            redis_client.delete(*keys_to_delete)
        except RedisError:
            logger.warning("Redis session cache could not be cleared; MongoDB sessions are revoked")


def revoke_session(token: str) -> None:
    try:
        session = sessions_collection.find_one_and_delete({"token": token})
    except PyMongoError as exc:
        logger.exception("Unable to revoke login session")
        raise HTTPException(status_code=503, detail="Authentication service is unavailable") from exc

    if redis_client is None:
        return
    try:
        pipe = redis_client.pipeline()
        pipe.delete(f"mediguide:session:{token}")
        if session:
            pipe.srem(f"mediguide:patient-sessions:{session['patient_id']}", token)
        pipe.execute()
    except RedisError:
        logger.warning("Redis session cache could not be cleared; MongoDB session is revoked")


def invalidate_patient_cache(patient_id: str) -> None:
    if redis_client is None:
        return
    try:
        redis_client.delete(f"mediguide:patient:{patient_id}")
    except RedisError:
        logger.warning("Unable to invalidate patient cache in Redis")
