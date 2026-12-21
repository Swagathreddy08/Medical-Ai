from fastapi import APIRouter, HTTPException
from pymongo.errors import PyMongoError

from SCHEMA.doctor_schema import DoctorCreate
from model.doctor_model import create_doctor

path3 = APIRouter(prefix="/doctors", tags=["Doctors"])


@path3.post("")
def register_doctor(doctor: DoctorCreate):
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
