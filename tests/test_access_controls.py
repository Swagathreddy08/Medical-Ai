import asyncio
import os
import unittest
import hashlib
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException
from fastapi.testclient import TestClient

from SCHEMA.symptom_schema import symtomsinfo
from routers import Prouter, doctor_router, symptom_router
from services import auth_service
from workers import symptom_worker
from main import app


class ApplicationModernizationTests(unittest.TestCase):
    def test_liveness_endpoint_is_available(self):
        with TestClient(app) as client:
            response = client.get("/health/live")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "alive"})

    def test_security_headers_are_applied(self):
        with TestClient(app) as client:
            response = client.get("/health/live")

        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        self.assertEqual(response.headers["cache-control"], "no-store")


class PasswordHardeningTests(unittest.TestCase):
    def test_modern_password_format_is_verified(self):
        salt = "test-salt"
        password = "strong-password"
        patient = {
            "password_salt": salt,
            "password_hash": Prouter._encoded_password(password, salt),
        }

        self.assertTrue(Prouter._verify_password(password, patient))
        self.assertFalse(Prouter._verify_password("wrong-password", patient))

    def test_legacy_password_hash_is_accepted_for_migration(self):
        salt = "test-salt"
        password = "legacy-password"
        legacy_hash = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            120_000,
        ).hex()
        patient = {"password_salt": salt, "password_hash": legacy_hash}

        self.assertTrue(Prouter._verify_password(password, patient))


class AuthenticationTests(unittest.TestCase):
    def test_missing_bearer_token_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            auth_service.require_session(None)

        self.assertEqual(raised.exception.status_code, 401)

    def test_revoked_mongo_session_is_rejected_even_if_redis_has_a_copy(self):
        with (
            patch.object(auth_service.sessions_collection, "find_one", return_value=None),
            patch.object(auth_service.redis_client, "get", return_value=str(ObjectId())),
            patch.object(auth_service.patients_collection, "find_one") as find_patient,
        ):
            with self.assertRaises(HTTPException) as raised:
                auth_service.require_session("Bearer revoked-token")

        self.assertEqual(raised.exception.status_code, 401)
        find_patient.assert_not_called()

    def test_valid_session_loads_profile_without_password_fields(self):
        patient_id = str(ObjectId())
        document = {
            "_id": ObjectId(patient_id),
            "name": "Test Patient",
            "password_hash": "secret-hash",
            "password_salt": "secret-salt",
        }
        with (
            patch.object(
                auth_service.sessions_collection,
                "find_one",
                return_value={"patient_id": patient_id},
            ),
            patch.object(auth_service.redis_client, "get", return_value=None),
            patch.object(auth_service.patients_collection, "find_one", return_value=document),
            patch.object(auth_service.redis_client, "setex"),
        ):
            result = auth_service.require_session("Bearer valid-token")

        self.assertEqual(result["_id"], patient_id)
        self.assertNotIn("password_hash", result)
        self.assertNotIn("password_salt", result)

    def test_patient_profile_redacts_credentials(self):
        patient_id = str(ObjectId())
        document = {
            "_id": ObjectId(patient_id),
            "name": "Test Patient",
            "password_hash": "secret-hash",
            "password_salt": "secret-salt",
        }
        with (
            patch.object(Prouter, "require_session", return_value={"_id": patient_id}),
            patch.object(Prouter.patients_collection, "find_one", return_value=document),
        ):
            result = Prouter.get_patient(patient_id, "Bearer valid-token")

        self.assertNotIn("password_hash", result)
        self.assertNotIn("password_salt", result)

    def test_patient_cannot_read_another_profile(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        with (
            patch.object(Prouter, "require_session", return_value={"_id": own_id}),
            patch.object(Prouter.patients_collection, "find_one") as find_patient,
        ):
            with self.assertRaises(HTTPException) as raised:
                Prouter.get_patient(other_id, "Bearer valid-token")

        self.assertEqual(raised.exception.status_code, 403)
        find_patient.assert_not_called()

    def test_patient_cannot_update_another_profile(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        with patch.object(Prouter, "require_session", return_value={"_id": own_id}):
            with self.assertRaises(HTTPException) as raised:
                Prouter.update_patient(
                    other_id,
                    Prouter.pupdate(phone="1234567890"),
                    "Bearer valid-token",
                )

        self.assertEqual(raised.exception.status_code, 403)

    def test_patient_cannot_delete_another_profile(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        with patch.object(Prouter, "require_session", return_value={"_id": own_id}):
            with self.assertRaises(HTTPException) as raised:
                Prouter.delete_patient(other_id, "Bearer valid-token")

        self.assertEqual(raised.exception.status_code, 403)


class PatientDataAuthorizationTests(unittest.TestCase):
    def test_patient_cannot_queue_symptoms_for_another_account(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        symptoms = symtomsinfo(
            patient_id=other_id,
            symtoms="Persistent headache",
            duration="2 days",
            location="Hyderabad",
        )
        with patch.object(symptom_router, "require_session", return_value={"_id": own_id}):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    symptom_router.queue_symptom_assessment(
                        symptoms,
                        "Bearer valid-token",
                    )
                )

        self.assertEqual(raised.exception.status_code, 403)

    def test_patient_cannot_read_another_patients_job(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        job_id = "a" * 32
        with (
            patch.object(symptom_router, "require_session", return_value={"_id": own_id}),
            patch.object(symptom_router.redis_client, "hgetall", return_value={
                "patient_id": other_id,
                "status": "completed",
                "result": "{}",
            }),
        ):
            with self.assertRaises(HTTPException) as raised:
                symptom_router.get_symptom_job(job_id, "Bearer valid-token")

        self.assertEqual(raised.exception.status_code, 404)

    def test_patient_cannot_read_another_patients_history(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        with patch.object(symptom_router, "require_session", return_value={"_id": own_id}):
            with self.assertRaises(HTTPException) as raised:
                symptom_router.get_symptom_history(other_id, "Bearer valid-token")

        self.assertEqual(raised.exception.status_code, 403)

    def test_patient_cannot_submit_symptoms_for_another_account(self):
        own_id = str(ObjectId())
        other_id = str(ObjectId())
        symptoms = symtomsinfo(
            patient_id=other_id,
            symtoms="Persistent headache",
            duration="2 days",
            location="Hyderabad",
        )
        with (
            patch.object(symptom_router, "require_session", return_value={"_id": own_id}),
            patch.object(symptom_router, "classify_intent") as classify,
        ):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    symptom_router.submit_symptoms(
                        symptoms,
                        "Bearer valid-token",
                    )
                )

        self.assertEqual(raised.exception.status_code, 403)
        classify.assert_not_called()

    def test_doctor_registration_is_disabled_without_admin_key(self):
        with patch.dict(os.environ, {"DOCTOR_ADMIN_API_KEY": ""}):
            with self.assertRaises(HTTPException) as raised:
                doctor_router.register_doctor(doctor=None)

        self.assertEqual(raised.exception.status_code, 503)

    def test_doctor_registration_rejects_an_invalid_admin_key(self):
        with (
            patch.dict(os.environ, {"DOCTOR_ADMIN_API_KEY": "expected-secret"}),
            patch.object(doctor_router, "create_doctor") as create_doctor,
        ):
            with self.assertRaises(HTTPException) as raised:
                doctor_router.register_doctor(doctor=None, admin_api_key="wrong-secret")

        self.assertEqual(raised.exception.status_code, 403)
        create_doctor.assert_not_called()


class QueueReliabilityTests(unittest.TestCase):
    def test_worker_reclaims_pending_stream_messages_before_new_messages(self):
        message = ("1-0", {"job": "{}"})
        with (
            patch.object(
                symptom_worker.redis_client,
                "xautoclaim",
                return_value=("0-0", [message], []),
            ),
            patch.object(symptom_worker.redis_client, "xreadgroup") as read_new,
        ):
            result = symptom_worker._next_message("consumer")

        self.assertEqual(result, message)
        read_new.assert_not_called()


if __name__ == "__main__":
    unittest.main()
