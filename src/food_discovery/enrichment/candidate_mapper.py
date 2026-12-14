"""Ephemeral provider candidates. Address components retain all reported aliases."""
import re

from food_discovery.matching.normalization import UNIT_PREFIX
from .provider_http import PlacesError

UNIT = re.compile(UNIT_PREFIX + r"[\w-]+", re.I)


def street_line(address):
    """Return the original street segment and its numbered-street match when parseable."""
    lines = [s.strip() for s in UNIT.sub("", address).split(",")]
    line = next((s for s in lines if re.match(r"^\d+[a-z]?\s+", s, re.I)), lines[0])
    return line, re.fullmatch(r"(\d+[a-z]?)\s+(.+)", line, re.I)


def _candidate(provider, external_id, name, formatted, components, latitude, longitude, categories, status=None):
    if not isinstance(external_id, str) or not external_id or (name is not None and not isinstance(name, str)):
        raise PlacesError("malformed", f"Invalid {provider} identity")
    address = {}
    for field, values in components.items():
        if not isinstance(values, (tuple, list)):
            values = [values]
        if any(v is not None and not isinstance(v, (str, int)) for v in values):
            raise PlacesError("malformed", f"Invalid {provider} address component")
        address[field] = [str(v) for v in values if v is not None and str(v).strip()]
    return dict(provider=provider, external_id=external_id, name=name, formatted=formatted,
                address=address, latitude=latitude, longitude=longitude, categories=categories,
                business_status=status)


def map_google_candidate(place):
    """Retain both administrative spellings and every typed address component."""
    parts = {}
    for part in place.get("addressComponents", []):
        for kind in part["types"]:
            parts.setdefault(kind, []).extend([part.get("longText"), part.get("shortText")])
    point = place.get("location") or {}
    if not isinstance(point, dict):
        raise PlacesError("malformed", "Invalid Google coordinates")
    return _candidate("google_places", place["id"], place.get("displayName", {}).get("text"),
                      place.get("formattedAddress"), parts, point.get("latitude"), point.get("longitude"),
                      place.get("types"), place.get("businessStatus"))


def map_foursquare_candidate(place):
    """Parse the numbered address when possible and retain separate neighborhood hints."""
    loc = place.get("location") or {}
    if not isinstance(loc, dict) or not isinstance(loc.get("address") or "", str):
        raise PlacesError("malformed", "Invalid Foursquare address")
    address = loc.get("address") or ""
    _, street = street_line(address)
    unit = UNIT.search(address + ", " + str(loc.get("address_extended") or ""))
    parts = dict(country=loc.get("country"), administrative_area_level_1=loc.get("region"),
                 administrative_area_level_2=loc.get("admin_region"),
                 postal_town=loc.get("post_town"), locality=loc.get("locality"),
                 neighborhood=loc.get("neighborhood"), postal_code=loc.get("postcode"),
                 street_number=street[1] if street else None, route=street[2] if street else None,
                 subpremise=unit[0] if unit else None)
    return _candidate("foursquare", place.get("fsq_place_id"), place.get("name"),
                      loc.get("formatted_address") or address, parts, place.get("latitude"),
                      place.get("longitude"), place.get("categories"))


def map_geoapify_candidate(feature):
    """Map GeoJSON point order and structured address fields without filling evidence gaps."""
    p = feature["properties"]
    point = feature.get("geometry") or {}
    if not isinstance(point, dict) or not isinstance(p.get("address_line1") or "", str):
        raise PlacesError("malformed", "Invalid Geoapify geometry or address")
    coords = point.get("coordinates") if point.get("type") == "Point" else None
    lon, lat = coords[:2] if isinstance(coords, list) and len(coords) >= 2 else (p.get("lon"), p.get("lat"))
    parts = dict(country=[p.get("country"), p.get("country_code")],
                 administrative_area_level_1=[p.get("state"), p.get("state_code")],
                 locality=p.get("city"), neighborhood=[p.get("suburb"), p.get("district"), p.get("quarter")],
                 street_number=p.get("housenumber"), route=p.get("street"), postal_code=p.get("postcode"))
    unit = UNIT.search(p.get("address_line1") or "")
    parts["subpremise"] = unit[0] if unit else None
    return _candidate("geoapify", p.get("place_id"), p.get("name"), p.get("formatted"), parts,
                      lat, lon, p.get("categories"))
