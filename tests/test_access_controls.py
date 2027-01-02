import asyncio
import unittest
import hashlib
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import HTTPException
from fastapi.testclient import TestClient
from redis.exceptions import TimeoutError as RedisTimeoutError

from SCHEMA.symptom_schema import symtomsinfo
from routers import Prouter, symptom_router
from services import auth_service
from workers import symptom_worker
from main import app


class ApplicationModernizationTests(unittest.TestCase):
    def test_google_places_search_replaces_doctor_registry_route(self):
        paths = app.openapi()["paths"]

        self.assertNotIn("/doctors", paths)
        self.assertIn("/symptoms/{symptom_id}/doctors", paths)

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

    def test_request_bodies_over_one_megabyte_are_rejected(self):
        with TestClient(app) as client:
            response = client.post(
                "/auth/login",
                content=b"x" * (1024 * 1024 + 1),
                headers={"Content-Type": "application/json"},
            )

        self.assertEqual(response.status_code, 413)

    def test_request_id_is_replaced_when_malformed(self):
        with TestClient(app) as client:
            response = client.get(
                "/health/live",
                headers={"X-Request-ID": "bad id with spaces"},
            )

        request_id = response.headers["x-request-id"]
        self.assertRegex(request_id, r"^[a-f0-9]{32}$")


class PasswordHardeningTests(unittest.TestCase):
    def test_malformed_modern_password_format_is_rejected(self):
        patient = {
            "password_salt": "test-salt",
            "password_hash": "pbkdf2_sha256$not-an-iteration$count",
        }

        self.assertFalse(Prouter._verify_password("strong-password", patient))

    def test_excessive_password_iterations_are_rejected(self):
        patient = {
            "password_salt": "test-salt",
            "password_hash": "pbkdf2_sha256$9999999999$digest",
        }

        self.assertFalse(Prouter._verify_password("strong-password", patient))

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

class QueueReliabilityTests(unittest.TestCase):
    def test_worker_retries_after_redis_blocking_read_timeout(self):
        with (
            patch.object(
                symptom_worker,
                "_next_message",
                side_effect=RedisTimeoutError("read timed out"),
            ),
            patch.object(symptom_worker.asyncio, "sleep", new=AsyncMock()) as sleep,
        ):
            result = asyncio.run(symptom_worker._next_message_or_retry("consumer"))

        self.assertIsNone(result)
        sleep.assert_awaited_once_with(1)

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
