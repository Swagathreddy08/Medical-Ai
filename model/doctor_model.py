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


def find_nearby_doctors(
    specialty: str,
    location: str,
    is_emergency: bool = False,
) -> list[dict]:
    location_pattern = re.escape(location.strip()[:100])
    if not location_pattern:
        return []

    specialty_name = specialty.strip()[:100] or "General Medicine"
    if re.search(r"\b(general|family|primary care|gp)\b", specialty_name, re.IGNORECASE):
        specialty_names = (
            "general",
            "family medicine",
            "family practice",
            "primary care",
        )
    else:
        specialty_names = (specialty_name,)

    specialty_matches = [
        {"specialty": {"$regex": re.escape(name), "$options": "i"}}
        for name in specialty_names
    ]
    if is_emergency:
        specialty_matches.append(
            {"specialty": {"$regex": "emergency", "$options": "i"}}
        )

    query = {
        "$and": [
            {"address": {"$regex": location_pattern, "$options": "i"}},
            {"$or": specialty_matches},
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


def find_assessment_doctors(
    specialty: str,
    location: str,
    is_medical: bool,
    is_emergency: bool,
) -> list[dict]:
    if not is_medical:
        return []
    if location.strip():
        return find_nearby_doctors(specialty, location, is_emergency)
    if is_emergency:
        return find_emergency_doctors(specialty)
    return []
