"""Google Places search and details with legacy field masks and quota buckets."""
import os
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

from .provider_http import PlacesError, record_request

from food_discovery.core.api_usage import reserve_usage

load_dotenv()
BASE = "https://places.googleapis.com/v1/places"
TEXT_SEARCH_FIELDS = (
    "places.id,places.displayName,places.formattedAddress,places.addressComponents,"
    "places.location,places.primaryType,places.types,places.businessStatus"
)
PLACE_DETAILS_FIELDS = (
    "id,displayName,formattedAddress,addressComponents,location,primaryType,types,"
    "businessStatus,googleMapsUri,websiteUri,nationalPhoneNumber,internationalPhoneNumber,"
    "regularOpeningHours,rating,userRatingCount,priceLevel,attributions"
)


def request(method, url, mask, operation, **kwargs):
    key = os.getenv("GOOGLE_PLACES_API_KEY", "").strip()
    if not key:
        raise PlacesError("missing_key", "Set GOOGLE_PLACES_API_KEY before querying Places")
    if not reserve_usage("google_places", operation):
        raise PlacesError("local_quota", f"Local cutoff reached for {operation}")
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": mask, "Content-Type": "application/json"}
    record_request("google_places", operation)
    try:
        response = httpx.request(method, url, headers=headers, timeout=20, **kwargs)
    except httpx.TimeoutException:
        raise PlacesError("timeout", "Google Places request timed out") from None
    except httpx.RequestError:
        raise PlacesError("network", "Google Places network failure") from None
    if not response.is_success:
        # Inspect structured reasons only. Never echo Google's body or credentials.
        try:
            error = response.json()["error"]
            status = error.get("status")
            reasons = {d.get("reason") for d in error.get("details", []) if isinstance(d, dict)}
        except (ValueError, KeyError, TypeError, AttributeError):
            status, reasons = None, set()
        code = response.status_code
        if "RATE_LIMIT_EXCEEDED" in reasons and "QUOTA_EXCEEDED" not in reasons:
            kind = "rate_limit"
        elif code == 429 or status == "RESOURCE_EXHAUSTED" or reasons & {"RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED"}:
            kind = "quota"
        elif code == 402 or any("BILLING" in str(r) for r in reasons):
            kind = "billing"
        elif code in (401, 403) or any("API_KEY" in str(r) for r in reasons):
            kind = "authentication"
        else:
            kind = "server" if code >= 500 else "invalid_request"
        raise PlacesError(kind, f"Google Places {kind} error (HTTP {code})")
    try:
        data = response.json()
    except (ValueError, UnicodeError):
        data = None
    if not isinstance(data, dict):
        raise PlacesError("malformed", "Invalid Google Places JSON response")
    return data


def valid_candidate(place):
    if not isinstance(place, dict) or not isinstance(place.get("id"), str) or not place["id"]:
        return False
    name = place.get("displayName", {})
    components = place.get("addressComponents", [])
    if not isinstance(name, dict) or not isinstance(name.get("text", ""), str):
        return False
    if not isinstance(components, list):
        return False
    for part in components:
        if not isinstance(part, dict) or not isinstance(part.get("types"), list):
            return False
        if not all(isinstance(t, str) for t in part["types"]):
            return False
        if not all(isinstance(part.get(k, ""), str) for k in ("shortText", "longText")):
            return False
    return True


def search_places(query, region_code="CA"):
    data = request("POST", BASE + ":searchText", TEXT_SEARCH_FIELDS, "text_search_pro",
                   json={"textQuery": query, "regionCode": region_code,
                         "languageCode": "en", "pageSize": 5})
    places = data.get("places", [])
    if not isinstance(places, list) or not all(valid_candidate(p) for p in places):
        raise PlacesError("malformed", "Invalid Google Places search results")
    return places[:5]


def get_place_details(place_id):
    data = request("GET", f"{BASE}/{quote(place_id, safe='')}", PLACE_DETAILS_FIELDS,
                   "place_details_enterprise")
    if data.get("id") != place_id:
        raise PlacesError("malformed", "Google Places returned unexpected place details")
    return data
