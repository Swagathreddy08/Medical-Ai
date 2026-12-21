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
    query = {
        "$or": [
            {"available_24x7": True},
            {"specialty": {"$regex": specialty, "$options": "i"}},
            {"specialty": {"$regex": "emergency", "$options": "i"}},
        ]
    }
    records = list(doctors_collection.find(query).limit(10))
    for record in records:
        record["_id"] = str(record["_id"])
        record.pop("created_at", None)
    return records
