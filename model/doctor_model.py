import re
from datetime import datetime, timezone

from database.connection import doctors_collection


def create_doctor(doctor_data: dict) -> str:
    record = {
        **doctor_data,
        "created_at": datetime.now(timezone.utc),
    }
    result = doctors_collection.insert_one(record)
    return str(result.inserted_id)


def find_emergency_doctors(specialty: str) -> list[dict]:
    specialty_pattern = re.escape(specialty.strip()[:100]) or "General Medicine"
    query = {
        "$or": [
            {"specialty": {"$regex": specialty_pattern, "$options": "i"}},
            {"specialty": {"$regex": "emergency", "$options": "i"}},
        ]
    }
    records = list(
        doctors_collection.find(query)
        .sort("available_24x7", -1)
        .limit(10)
    )
    for record in records:
        record["_id"] = str(record["_id"])
        record.pop("created_at", None)
    return records
