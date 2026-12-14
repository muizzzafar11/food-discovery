"""Foursquare Places search and explicit details, restricted to Pro fields."""
from urllib.parse import quote

from .provider_http import PlacesError, credential, get_json

BASE = "https://places-api.foursquare.com/places"
FIELDS = "fsq_place_id,name,location,latitude,longitude,categories"


def _get(path, operation, **params):
    key = credential("foursquare")
    return get_json("foursquare", "pro", operation, BASE + path, params={**params, "fields": FIELDS},
                    headers={"Authorization": f"Bearer {key}", "X-Places-Api-Version": "2025-06-17",
                             "Accept": "application/json"})


def search_places(query: str, near: str, limit: int = 10) -> list[dict]:
    """Use the seller's original name and mapped geography, with one results page."""
    if not query.strip() or not near.strip() or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Foursquare requires a name, mapped geography and limit of 1–10")
    rows = _get("/search", "search", query=query, near=near, limit=limit).get("results")
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("fsq_place_id"), str)
                                             and r["fsq_place_id"] for r in rows):
        raise PlacesError("malformed", "Invalid Foursquare results")
    return rows[:limit]


def get_place_details(place_id: str) -> dict:
    """Fetch one explicitly selected listing using the same Pro bucket as search."""
    data = _get("/" + quote(place_id, safe=""), "details")
    if data.get("fsq_place_id") != place_id:
        raise PlacesError("malformed", "Unexpected Foursquare details ID")
    return data
