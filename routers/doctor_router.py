import hmac
import os

from fastapi import APIRouter, Header, HTTPException
from pymongo.errors import PyMongoError

from SCHEMA.doctor_schema import DoctorCreate
from model.doctor_model import create_doctor

path3 = APIRouter(prefix="/doctors", tags=["Doctors"])


@path3.post("")
def register_doctor(
    doctor: DoctorCreate,
    admin_api_key: str | None = Header(default=None, alias="X-Admin-API-Key"),
):
    expected_key = os.getenv("DOCTOR_ADMIN_API_KEY")
    if not expected_key:
        raise HTTPException(
            status_code=503,
            detail="Doctor registration is disabled until an administrator key is configured",
        )
    supplied_key = admin_api_key or ""
    if not hmac.compare_digest(supplied_key.encode(), expected_key.encode()):
        raise HTTPException(status_code=403, detail="Administrator authorization required")

    try:
        doctor_id = create_doctor(doctor.model_dump())
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Doctor service is temporarily unavailable",
        ) from exc

    return {
        "message": "Doctor registered successfully",
        "doctor_id": doctor_id,
        "doctor": doctor.model_dump(),
    }
