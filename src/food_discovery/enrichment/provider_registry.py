"""Provider endpoints and attribution. Searches receive only the original seller and inventory."""
from . import foursquare, geoapify, google_places
from .candidate_mapper import map_foursquare_candidate, map_geoapify_candidate, map_google_candidate
from .provider_http import PlacesError, credential
from .seller_enricher import build_search_query, hierarchy


def google_search(seller, inventory):
    return google_places.search_places(build_search_query(seller, inventory))


def area(seller, inventory):
    chain = hierarchy(seller, inventory)
    location = {loc["kind"]: loc["name"] for loc in chain}
    if not all(location.get(k) for k in ("city", "province", "country")):
        raise PlacesError("geography", "Seller needs a mapped city, province and country")
    return location


def foursquare_search(seller, inventory):
    location = area(seller, inventory)
    near = ", ".join(location[k] for k in ("search_area", "city", "province", "country") if k in location)
    return foursquare.search_places(seller["name"], near)


def geoapify_search(seller, inventory):
    return geoapify.search_places(seller["name"], area(seller, inventory), seller.get("seller_type_ids"))


PROVIDERS = {
    "google_places": dict(search=google_search, details=google_places.get_place_details,
                          mapper=map_google_candidate, bucket="text_search_pro", attribution="Google Maps"),
    "foursquare": dict(search=foursquare_search, details=foursquare.get_place_details,
                       mapper=map_foursquare_candidate, bucket="pro", attribution="Powered by Foursquare"),
    "geoapify": dict(search=geoapify_search, details=geoapify.get_place_details, mapper=map_geoapify_candidate,
                     bucket="credits", attribution="Powered by Geoapify (https://www.geoapify.com/) | © OpenStreetMap contributors (https://www.openstreetmap.org/copyright)"),
}
PROVIDER_ORDER = tuple(PROVIDERS)


def unavailable_reason(provider):
    try:
        credential(provider)
    except PlacesError as exc:
        return str(exc)
    return None


def candidates(provider, seller, inventory):
    config = PROVIDERS[provider]
    return [config["mapper"](row) for row in config["search"](seller, inventory)]
