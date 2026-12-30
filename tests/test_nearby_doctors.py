import asyncio
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from pydantic import ValidationError

from AI.intent import IntentClassification
from SCHEMA.symptom_schema import symtomsinfo
from model.doctor_model import find_assessment_doctors, find_nearby_doctors
from routers import symptom_router
from workers import symptom_worker


class NearbyDoctorSearchTests(unittest.TestCase):
    def test_symptom_submission_requires_a_nonblank_location(self):
        with self.assertRaises(ValidationError):
            symtomsinfo(
                patient_id=str(ObjectId()),
                symtoms="Fever since yesterday",
                duration="1 day",
            )

        with self.assertRaises(ValidationError):
            symtomsinfo(
                patient_id=str(ObjectId()),
                symtoms="Fever since yesterday",
                duration="1 day",
                location=" ",
            )

    def test_search_matches_escaped_location_and_general_specialty_aliases(self):
        doctor_id = ObjectId()
        doctor = {"_id": doctor_id, "name": "Dr. Example", "created_at": "internal"}
        collection = MagicMock()
        collection.find.return_value.sort.return_value.limit.return_value = [doctor]

        with patch("model.doctor_model.doctors_collection", collection):
            results = find_nearby_doctors("General Practitioner (GP)", "A+B")

        query = collection.find.call_args.args[0]
        self.assertEqual(query["$and"][0]["address"]["$regex"], r"A\+B")
        specialty_patterns = [
            item["specialty"]["$regex"] for item in query["$and"][1]["$or"]
        ]
        self.assertIn("general", specialty_patterns)
        self.assertEqual(results[0]["_id"], str(doctor_id))
        self.assertNotIn("created_at", results[0])

    def test_nonmedical_assessment_does_not_search_for_doctors(self):
        with (
            patch("model.doctor_model.find_nearby_doctors") as nearby,
            patch("model.doctor_model.find_emergency_doctors") as emergency,
        ):
            results = find_assessment_doctors(
                "General Medicine",
                "Hyderabad",
                is_medical=False,
                is_emergency=False,
            )

        self.assertEqual(results, [])
        nearby.assert_not_called()
        emergency.assert_not_called()

    def test_queued_submission_carries_location_to_the_worker(self):
        patient_id = str(ObjectId())
        request = symtomsinfo(
            patient_id=patient_id,
            symtoms="Fever since yesterday",
            duration="1 day",
            location="Hyderabad",
        )
        with (
            patch.object(symptom_router, "require_session", return_value={"_id": patient_id}),
            patch.object(symptom_router, "redis_client") as redis,
        ):
            response = asyncio.run(
                symptom_router.queue_symptom_assessment(request, "Bearer test-token")
            )

        pipe = redis.pipeline.return_value
        queued_job = json.loads(pipe.xadd.call_args.args[1]["job"])
        self.assertEqual(response["status"], "queued")
        self.assertEqual(queued_job["location"], "Hyderabad")

    def test_direct_assessment_returns_matches_without_persisting_location(self):
        patient_id = str(ObjectId())
        classification = IntentClassification(
            category="medical",
            is_medical=True,
            is_emergency=False,
            specialty="General Medicine",
            urgency="routine",
            understood_concern="Fever",
            missing_information=[],
        )
        doctors = [{"name": "Dr. Example", "address": "Hyderabad"}]
        request = symtomsinfo(
            patient_id=patient_id,
            symtoms="Fever since yesterday",
            duration="1 day",
            location="Hyderabad",
        )
        with (
            patch.object(symptom_router, "require_session", return_value={"_id": patient_id}),
            patch.object(symptom_router, "classify_intent", new=AsyncMock(return_value=classification)),
            patch.object(symptom_router, "find_assessment_doctors", return_value=doctors) as search,
            patch.object(symptom_router, "create_symptom", return_value="symptom-id") as create,
        ):
            response = asyncio.run(
                symptom_router.submit_symptoms(request, "Bearer test-token")
            )

        self.assertEqual(response["nearby_doctors"], doctors)
        search.assert_called_once_with("General Medicine", "Hyderabad", True, False)
        self.assertNotIn("location", create.call_args.args[0])

    def test_queued_assessment_uses_location_for_doctor_lookup(self):
        patient_id = str(ObjectId())
        classification = IntentClassification(
            category="medical",
            is_medical=True,
            is_emergency=False,
            specialty="General Medicine",
            urgency="routine",
            understood_concern="Fever",
            missing_information=[],
        )
        doctors = [{"name": "Dr. Example", "address": "Hyderabad"}]
        job = {
            "job_id": "a" * 32,
            "patient_id": patient_id,
            "symtoms": "Fever since yesterday",
            "duration": "1 day",
            "location": "Hyderabad",
        }
        with (
            patch.object(
                symptom_worker.patients_collection,
                "find_one",
                return_value={"_id": ObjectId(patient_id)},
            ),
            patch.object(symptom_worker, "classify_intent", new=AsyncMock(return_value=classification)),
            patch.object(symptom_worker, "find_assessment_doctors", return_value=doctors) as search,
            patch.object(symptom_worker, "create_queued_symptom", return_value="symptom-id"),
        ):
            result = asyncio.run(symptom_worker.process_job(job))

        self.assertEqual(result["nearby_doctors"], doctors)
        search.assert_called_once_with("General Medicine", "Hyderabad", True, False)


if __name__ == "__main__":
    unittest.main()
