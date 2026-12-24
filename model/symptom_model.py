
from datetime import datetime, timezone

from database.connection import symptoms_collection


def create_symptom(symptom_data: dict, queue_job_id: str | None = None) -> str:
    symptom_record = {
        **symptom_data,
        "created_at": datetime.now(timezone.utc),
    }
    if queue_job_id:
        symptom_record["queue_job_id"] = queue_job_id
        symptoms_collection.update_one(
            {"queue_job_id": queue_job_id},
            {"$setOnInsert": symptom_record},
            upsert=True,
        )
        record = symptoms_collection.find_one(
            {"queue_job_id": queue_job_id},
            {"_id": 1},
        )
        if record is None:
            raise RuntimeError("Unable to retrieve idempotent symptom record")
        return str(record["_id"])

    result = symptoms_collection.insert_one(symptom_record)

    return str(result.inserted_id)


def create_queued_symptom(symptom_data: dict, queue_job_id: str) -> str:
    return create_symptom(symptom_data, queue_job_id=queue_job_id)


def get_patient_symptoms(patient_id: str) -> list[dict]:
    history = list(
        symptoms_collection.find(
            {"patient_id": patient_id}
        ).sort("created_at", -1)
    )

    for record in history:
        record["_id"] = str(record["_id"])

    return history
