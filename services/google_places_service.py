import os
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

load_dotenv()

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELD_MASK = (
    "places.displayName,"
    "places.formattedAddress,"
    "places.googleMapsUri"
)
PLACES_TIMEOUT_SECONDS = 10.0


class GooglePlacesSearchError(RuntimeError):
    """Raised when Google Places cannot return a usable search result."""


async def search_google_doctors(specialty: str, location: str) -> list[dict[str, str]]:
    api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    if not api_key:
        raise GooglePlacesSearchError(
            "Google Places is not configured. Set GOOGLE_MAPS_API_KEY."
        )

    specialty = specialty.strip()[:100]
    location = location.strip()[:100]
    if not specialty or not location:
        raise ValueError("A specialty and location are required for doctor search.")

    payload = {
        "textQuery": f"{specialty} doctors in {location}",
        "includedType": "doctor",
        "strictTypeFiltering": True,
        "maxResultCount": 10,
    }
    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": PLACES_FIELD_MASK,
    }

    try:
        async with httpx.AsyncClient(timeout=PLACES_TIMEOUT_SECONDS) as client:
            response = await client.post(
                PLACES_SEARCH_URL,
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise GooglePlacesSearchError(
            f"Google Places request failed with HTTP {exc.response.status_code}. "
            "Check the API key, Places API access, and billing."
        ) from exc
    except httpx.RequestError as exc:
        raise GooglePlacesSearchError("Could not reach Google Places.") from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise GooglePlacesSearchError("Google Places returned invalid JSON.") from exc

    if not isinstance(data, dict):
        raise GooglePlacesSearchError("Google Places returned an invalid response.")

    places = data.get("places", [])
    if not isinstance(places, list):
        raise GooglePlacesSearchError("Google Places returned an invalid places list.")

    results = []
    for place in places:
        if not isinstance(place, dict):
            continue
        display_name = place.get("displayName")
        name = display_name.get("text") if isinstance(display_name, dict) else None
        address = place.get("formattedAddress")
        maps_url = place.get("googleMapsUri")
        if not all(isinstance(value, str) and value for value in (name, address, maps_url)):
            continue
        parsed_url = urlsplit(maps_url)
        hostname = parsed_url.hostname or ""
        if parsed_url.scheme != "https" or not (
            hostname == "google.com"
            or hostname.endswith(".google.com")
            or hostname == "goo.gl"
            or hostname.endswith(".goo.gl")
        ):
            continue
        results.append({
            "name": name,
            "address": address,
            "maps_url": maps_url,
        })

    return results
