import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from fastapi import HTTPException
from pydantic import ValidationError

from AI.intent import IntentClassification
from SCHEMA.places_search_schema import PlacesSearchRequest
from SCHEMA.symptom_schema import symtomsinfo
from routers import symptom_router
from services.google_places_service import (
    PLACES_FIELD_MASK,
    PLACES_SEARCH_URL,
    GooglePlacesSearchError,
    search_google_doctors,
)


class GooglePlacesServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_posts_minimal_fields_and_maps_results(self):
        response = MagicMock()
        response.raise_for_status = MagicMock()
        response.json.return_value = {
            "places": [
                {
                    "displayName": {"text": "Example Clinic"},
                    "formattedAddress": "Hyderabad, Telangana",
                    "googleMapsUri": "https://maps.google.com/example",
                }
            ]
        }
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.post = AsyncMock(return_value=response)

        with (
            patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": "test-key"}),
            patch(
                "services.google_places_service.httpx.AsyncClient",
                return_value=client,
            ),
        ):
            results = await search_google_doctors("General Medicine", "Hyderabad")

        call = client.post.await_args
        self.assertEqual(call.args[0], PLACES_SEARCH_URL)
        self.assertEqual(call.kwargs["json"]["textQuery"], "General Medicine doctors in Hyderabad")
        self.assertEqual(call.kwargs["headers"]["X-Goog-Api-Key"], "test-key")
        self.assertEqual(call.kwargs["headers"]["X-Goog-FieldMask"], PLACES_FIELD_MASK)
        self.assertEqual(results, [{
            "name": "Example Clinic",
            "address": "Hyderabad, Telangana",
            "maps_url": "https://maps.google.com/example",
        }])

    async def test_missing_api_key_fails_explicitly_without_requesting_google(self):
        with (
            patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": ""}),
            patch("services.google_places_service.httpx.AsyncClient") as client,
        ):
            with self.assertRaisesRegex(
                GooglePlacesSearchError,
                "Set GOOGLE_MAPS_API_KEY",
            ):
                await search_google_doctors("General Medicine", "Hyderabad")

        client.assert_not_called()


class GooglePlacesSearchRouteTests(unittest.TestCase):
    def test_only_owner_can_search_places_for_medical_assessment(self):
        patient_id = str(ObjectId())
        symptom_id = str(ObjectId())
        doctors = [{"name": "Example Clinic"}]
        with (
            patch.object(
                symptom_router,
                "require_session",
                return_value={"_id": patient_id},
            ),
            patch.object(symptom_router, "symptoms_collection") as collection,
            patch.object(
                symptom_router,
                "search_google_doctors",
                new=AsyncMock(return_value=doctors),
            ) as search,
        ):
            collection.find_one.return_value = {
                "patient_id": patient_id,
                "is_medical": True,
                "suggested_specialty": "General Medicine",
            }
            result = asyncio.run(symptom_router.search_doctors_for_symptom(
                symptom_id,
                PlacesSearchRequest(location="Hyderabad"),
                "Bearer test-token",
            ))

        self.assertEqual(result, {"doctors": doctors})
        collection.find_one.assert_called_once_with({
            "_id": ObjectId(symptom_id),
            "patient_id": patient_id,
        })
        search.assert_awaited_once_with("General Medicine", "Hyderabad")

    def test_nonmedical_assessment_does_not_call_google(self):
        patient_id = str(ObjectId())
        symptom_id = str(ObjectId())
        with (
            patch.object(
                symptom_router,
                "require_session",
                return_value={"_id": patient_id},
            ),
            patch.object(symptom_router, "symptoms_collection") as collection,
            patch.object(
                symptom_router,
                "search_google_doctors",
                new=AsyncMock(),
            ) as search,
        ):
            collection.find_one.return_value = {
                "patient_id": patient_id,
                "is_medical": False,
                "suggested_specialty": "General Medicine",
            }
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(symptom_router.search_doctors_for_symptom(
                    symptom_id,
                    PlacesSearchRequest(location="Hyderabad"),
                    "Bearer test-token",
                ))

        self.assertEqual(raised.exception.status_code, 409)
        search.assert_not_awaited()

    def test_location_is_not_persisted_in_queued_jobs_or_symptom_records(self):
        patient_id = str(ObjectId())
        request = symtomsinfo(
            patient_id=patient_id,
            symtoms="Fever since yesterday",
            duration="1 day",
            location="Hyderabad",
        )
        with (
            patch.object(
                symptom_router,
                "require_session",
                return_value={"_id": patient_id},
            ),
            patch.object(symptom_router, "redis_client") as redis,
        ):
            asyncio.run(symptom_router.queue_symptom_assessment(
                request,
                "Bearer test-token",
            ))
        queued_job = json.loads(
            redis.pipeline.return_value.xadd.call_args.args[1]["job"]
        )
        self.assertNotIn("location", queued_job)

        classification = IntentClassification(
            category="medical",
            is_medical=True,
            is_emergency=False,
            specialty="General Medicine",
            urgency="routine",
            understood_concern="Fever",
            missing_information=[],
        )
        with (
            patch.object(
                symptom_router,
                "require_session",
                return_value={"_id": patient_id},
            ),
            patch.object(
                symptom_router,
                "classify_intent",
                new=AsyncMock(return_value=classification),
            ),
            patch.object(
                symptom_router,
                "create_symptom",
                return_value=str(ObjectId()),
            ) as create,
        ):
            asyncio.run(symptom_router.submit_symptoms(
                request,
                "Bearer test-token",
            ))

        self.assertNotIn("location", create.call_args.args[0])

    def test_symptom_assessment_requires_a_nonblank_location(self):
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
