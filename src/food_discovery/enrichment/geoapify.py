"""Geoapify named food POIs within an independently identified city's boundary."""
import time
from functools import lru_cache

from food_discovery.matching.normalization import normalize_text
from .provider_http import PlacesError, credential, get_json

BASE = "https://api.geoapify.com"
CATEGORY = {"restaurant": "catering.restaurant", "cafe": "catering.cafe",
            "bakery": "commercial.food_and_drink.bakery", "home_bakery": "commercial.food_and_drink.bakery",
            "butcher": "commercial.food_and_drink.butcher", "seafood_shop": "commercial.food_and_drink.seafood",
            "grocery": "commercial.supermarket,commercial.food_and_drink",
            "convenience_store": "commercial.convenience", "specialty_food_shop": "commercial.food_and_drink"}
BROAD = "catering,commercial.food_and_drink,commercial.marketplace,commercial.kiosk"
_last_request = 0.0


def _features(path, operation, **params):
    """All three bounded operations reserve a single credit, including empty searches."""
    global _last_request
    key = credential("geoapify")
    time.sleep(max(0, 0.21 - (time.monotonic() - _last_request)))
    _last_request = time.monotonic()
    data = get_json("geoapify", "credits", operation, BASE + path, params={**params, "apiKey": key})
    rows = data.get("features")
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("properties"), dict)
                                             for r in rows):
        raise PlacesError("malformed", "Invalid Geoapify features")
    return rows


@lru_cache(maxsize=128)
def city_boundary(city, province, country):
    """Cache only unique geocoded cities agreeing with every source administrative level."""
    rows = _features("/v1/geocode/search", "geocoding", text=", ".join((city, province, country)),
                     type="city", limit=5, lang="en")
    ids = set()
    for row in rows:
        p = row["properties"]
        if any(p.get(k) is not None and not isinstance(p[k], str) for k in ("city", "state", "country")):
            raise PlacesError("malformed", "Invalid Geoapify geocoding fields")
        if (p.get("result_type") == "city" and isinstance(p.get("place_id"), str) and p["place_id"]
                and all(normalize_text(p.get(field)) == normalize_text(expected)
                        for field, expected in (("city", city), ("state", province), ("country", country)))):
            ids.add(p["place_id"])
    return ids.pop() if len(ids) == 1 else None


def search_places(query: str, location: dict, seller_type_ids=None, limit: int = 10) -> list[dict]:
    """Search a bounded single page, without broadening a failed name search."""
    credential("geoapify")
    if not query.strip() or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("Geoapify requires a name and limit of 1–20")
    spatial = location.get("filter")
    if not spatial and all(location.get(k) for k in ("city", "province", "country")):
        boundary = city_boundary(location["city"], location["province"], location["country"])
        if boundary:
            spatial = "place:" + boundary
    if not spatial:
        raise PlacesError("geography", "No reliably resolved Geoapify search area")
    categories = {category for k in seller_type_ids or [] for category in CATEGORY.get(k, BROAD).split(",")}
    rows = _features("/v2/places", "places", name=query, categories=",".join(sorted(categories)) or BROAD,
                     filter=spatial, limit=limit)
    if any(not isinstance(r["properties"].get("place_id"), str) or not r["properties"]["place_id"] for r in rows):
        raise PlacesError("malformed", "Missing Geoapify place ID")
    named = []
    for row in rows[:limit]:
        p = row["properties"]
        categories = p.get("categories", [])
        if (not isinstance(categories, list) or not all(isinstance(c, str) for c in categories)
                or not isinstance(p.get("name") or "", str)):
            raise PlacesError("malformed", "Invalid Geoapify business fields")
        if p.get("name") and any(c.startswith(("catering", "commercial")) for c in categories):
            named.append(row)
    return named


def get_place_details(place_id: str) -> dict:
    """The single details feature costs one credit. Verify the provider ID before display."""
    rows = _features("/v2/place-details", "details", id=place_id, features="details")
    if len(rows) != 1 or rows[0]["properties"].get("place_id") != place_id:
        raise PlacesError("malformed", "Unexpected Geoapify details ID")
    return rows[0]["properties"]
