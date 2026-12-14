"""Shared deterministic place identity decisions using source-owned seller evidence."""

import re
from collections.abc import Iterator
from typing import Literal

from food_discovery.matching.normalization import (
    normalize_business_name, normalize_postal_code, normalize_unit,
)

from food_discovery.mapping.inventory_mapper import normalize

from .candidate_mapper import UNIT, map_google_candidate, street_line

type Evidence = tuple[str, Literal["agree", "conflict", "missing", "optional"], str]


def hierarchy(seller: dict, inventory: dict) -> list[dict]:
    """Follow mapped parent IDs to obtain the locality, province and country for comparison."""
    locations = {loc["id"]: loc for loc in inventory["locations"]}
    chain = []
    loc = locations.get(seller["location_id"])
    while loc:
        chain.append(loc)
        loc = locations.get(loc["parent_id"])
    return chain


def build_search_query(seller: dict, location_inventory: dict) -> str | None:
    """Use original spelling, address and mapped geography to retrieve possible listings."""
    chain = hierarchy(seller, location_inventory)
    if not chain or not normalize(seller["name"] or ""):
        return None
    address = next(iter(sorted(seller["addresses"])), "")
    return " ".join(filter(None, [seller["name"], address, *(loc["name"] for loc in chain)]))


def classify_name(seller_name: str, candidate_name: str) -> str:
    """Compare complete word sequences. Containment reports an extension in either direction."""
    left = normalize_business_name(seller_name)
    right = normalize_business_name(candidate_name)
    if not left or not right:
        return "conflict"
    if left == right:
        if normalize(seller_name) == normalize(candidate_name):
            return "exact"
        return "normalized_equivalent"
    shorter, longer = sorted((left, right), key=len)
    if f" {shorter} " in f" {longer} ":
        return "extended"
    return "conflict"


def names(location: dict) -> set[str]:
    """Collect accepted inventory spellings for one mapped administrative area."""
    return {normalize(n) for n in [location["name"], *location["aliases"]]}


def component_names(components: dict, *types: str) -> set[str]:
    """Extract normalized short and long forms for the requested component types."""
    return {normalize(value) for kind in types for value in components.get(kind, [])}


def compare(field: str, expected: set, received: set, *, optional: bool = False) -> Evidence:
    """Return a labeled decision, including whether missing evidence blocks a match."""
    if not received:
        return field, "optional" if optional else "missing", "missing candidate data" + (" (optional)" if optional else "")
    if expected & received:
        return field, "agree", "match"
    return field, "conflict", f"conflict (expected {sorted(expected)}, received {sorted(received)})"


def location_checks(components: dict, chain: list[dict], inventory: dict) -> Iterator[Evidence]:
    """Compare mapped areas and aliases. A sibling search area can contradict a shared city."""
    if not chain or chain[0]["kind"] not in {"city", "search_area"}:
        yield "mapped locality", "missing", "seller has no mapped city or search area"
        return
    for loc in chain:
        if loc["kind"] == "country":
            yield compare("country", names(loc), component_names(components, "country"))
        if loc["kind"] == "province":
            province = component_names(components, "administrative_area_level_1")
            yield compare("province", names(loc), province, optional=True)
    city = next(loc for loc in chain if loc["kind"] == "city")
    areas = [loc for loc in inventory["locations"] if loc["parent_id"] == city["id"]]
    locality = component_names(components, "locality", "postal_town")
    local_names = names(city).union(*(names(area) for area in areas))
    if not locality:
        yield "locality", "missing", "missing candidate locality or postal town"
    elif locality - local_names:
        yield "locality", "conflict", f"conflict with {city['name']}: {sorted(locality - local_names)}"
    else:
        yield "locality", "agree", f"compatible with {city['name']}"
    if chain[0]["kind"] == "search_area":
        reported = locality | component_names(components, "neighborhood", "sublocality",
                                              "sublocality_level_1")
        siblings = [area["name"] for area in areas
                    if area["id"] != chain[0]["id"] and names(area) & reported]
        if siblings:
            yield "search area", "conflict", f"conflicting area: {', '.join(siblings)}"
        elif names(chain[0]) & reported:
            yield "search area", "agree", "match"
        else:
            yield "search area", "missing", f"missing evidence for {chain[0]['name']}"


POSTAL = re.compile(r"\b[a-z]\d[a-z]\s?\d[a-z]\d\b", re.I)
SUFFIXES = {"street": "st", "avenue": "ave", "road": "rd", "drive": "dr",
            "boulevard": "blvd", "lane": "ln", "court": "ct"}


def street_words(value: str) -> str:
    """Fold common route suffixes for street equality, retaining direction and name words."""
    return " ".join(SUFFIXES.get(w, w) for w in normalize(value).split())


def address_kind(address: str) -> str:
    """Recognize a named venue conservatively. Unrecognized street formats still block a link."""
    line = address.split(",")[0].strip()
    if re.match(r"^\d+[a-z]?\s+", line, re.I):
        return "numbered street"
    if re.fullmatch(r"[^\d,#]+\b(?:market|mall|centre|center|plaza|hall)", line, re.I):
        return "named venue"
    return "unparsed address"


def address_checks(address: str, components: dict) -> Iterator[Evidence]:
    """Compare each available address field independently so one agreement cannot mask a conflict."""
    postal = POSTAL.search(address)
    if postal:
        codes = {normalize_postal_code(code) for code in component_names(components, "postal_code")}
        yield compare("postal code", {normalize_postal_code(postal[0])}, codes, optional=True)

    else:
        yield "postal code", "optional", "missing seller postal code (optional)"

    unit = UNIT.search(address)
    line, match = street_line(address)
    venue = address_kind(address) == "named venue"
    if venue:
        yield "venue", "optional", "named venue unconfirmed"
    if not match and not venue:
        yield "street line", "missing", f"cannot parse seller street number and name from {line!r}"
    elif match:
        yield compare("street number", {normalize(match[1])}, component_names(components, "street_number"))
        routes = {street_words(r) for r in component_names(components, "route")}
        yield compare("street name", {street_words(match[2])}, routes)

    if unit:
        expected = normalize_unit(unit[0])
        received = {normalize_unit(v) for v in component_names(components, "subpremise")}
        yield compare("unit", {expected}, received, optional=True)


# Category and locality terms alone cannot distinguish an extended trading name.
GENERIC = set("the and of le la les de du local food foods cafe coffee bakery pizza restaurant "
              "grill express pho house sushi shawarma seafood market burger burgers fries kitchen "
              "bar diner bistro deli shop truck ice cream chicken fried steak tacos noodle noodles "
              "vietnamese chinese italian indian thai japanese korean mexican canadian".split())


def distinctive(name: str, chain: list[dict]) -> bool:
    """Require a non-category word outside the mapped geography for weak extended-name links."""
    generic = GENERIC.union(word for loc in chain for alias in names(loc) for word in alias.split())
    return any(len(word) >= 3 and word.isalpha() and word not in generic for word in name.split())


def decide_candidate(seller: dict, candidates: list[dict], location_inventory: dict, *,
                     diagnostics: list[dict] | None = None) -> tuple[str, str | None, list[str], str | None]:
    """Combine deterministic identity and geography evidence, then resolve distinct Place IDs.
    All extensions are directional. Component matches can establish ambiguity only.
    """
    chain = hierarchy(seller, location_inventory)
    seller_name = seller["name"] or ""
    name = normalize_business_name(seller_name) or ""
    parts = {normalize_business_name(p) for p in re.split(r"[/|;]", seller_name) if p.strip()}
    compound = len(parts) > 1
    component_ids: dict[str, set[str]] = {}
    plausible_ids: set[str] = set()
    contradicted_ids: set[str] = set()
    links: dict[str, tuple[str, str | None]] = {}
    addresses = seller["addresses"]
    kinds = [address_kind(address) for address in addresses]
    report_start = len(diagnostics) if diagnostics is not None else 0
    for place in candidates:
        if "external_id" not in place:  # Original Google-only public entry point.
            place = map_google_candidate(place)
        display = place["name"] or ""
        candidate_name = normalize_business_name(display) or ""
        classification = classify_name(seller_name, display)
        components = place["address"]
        geo = list(location_checks(components, chain, location_inventory))
        evidence = geo.copy()
        for address in addresses:
            evidence.extend((f"{field} [{address}]", passed, detail)
                            for field, passed, detail in address_checks(address, components))
        geography_confirmed = {"country", "province", "locality"} <= {
            field for field, state, _ in geo if state == "agree"}
        strong = ("numbered street" in kinds and geography_confirmed
                  and all(state == "agree" for _, state, _ in evidence))
        forward = classification != "extended" or f" {name} " in f" {candidate_name} "
        checks = [("name", classification != "conflict", classification)]
        conflicts = [field for field, state, _ in evidence if state == "conflict"]
        insufficient = [field for field, state, _ in evidence if state in {"missing", "optional"}]
        if classification == "conflict":
            conflicts.append("name")
        if not forward:
            conflicts.append("direction")
            checks.append(("direction", False, "complete seller name must occur in the candidate"))
        checks.extend((field, state in {"agree", "optional"}, detail) for field, state, detail in evidence)
        geography_ok = all(state in {"agree", "optional"} for _, state, _ in geo)
        if classification == "extended" or "named venue" in kinds:
            geography_ok = geography_ok and geography_confirmed
            checks.append(("required geography", geography_ok, "requires compatible country, province and locality"))
            if not geography_ok and not any(state == "conflict" for _, state, _ in geo):
                insufficient.append("required geography")

        plausible = not conflicts and geography_ok
        if plausible:
            plausible_ids.add(place["external_id"])
        status = "matched"
        if not addresses:
            insufficient.append("seller address")
        if classification == "extended" and not strong:
            status = "probable_match"
            insufficient.append("strong address evidence")
            for field, passed, detail in [
                ("distinctive name", distinctive(name, chain), "requires a word beyond categories and locality"),
                ("single identity", not compound, "compound names require stronger evidence"),
            ]:
                checks.append((field, passed, detail))
                if not passed:
                    insufficient.append(field)
        elif "named venue" in kinds:
            status = "probable_match"
        compatible = plausible and all(passed for _, passed, _ in checks)
        if compatible:
            confidence = "medium" if status == "probable_match" else None
            if strong:
                confidence = "high"
            previous = links.get(place["external_id"])
            if previous is None or strong or (status == "matched" and previous[0] == "probable_match"):
                links[place["external_id"]] = status, confidence
        component_only = (compound and candidate_name in parts
                          and all(state in {"agree", "optional"} for _, state, _ in evidence))
        if component_only:
            component_ids.setdefault(candidate_name, set()).add(place["external_id"])
        elif conflicts:
            contradicted_ids.add(place["external_id"])
        if diagnostics is not None:
            diagnostics.append({"place_id": place["external_id"], "normalized_seller_name": name, "normalized_candidate_name": candidate_name,
                                "name_match": classification, "strong_address_evidence": strong,
                                "address_evidence_type": kinds or ["no address"], "component_only": component_only,
                                "seller_units": [normalize_unit(m[0]) for a in addresses if (m := UNIT.search(a))],
                                "candidate_units": sorted(normalize_unit(v) for v in component_names(components, "subpremise")),
                                "checks": checks, "compatible": compatible, "plausible": plausible,
                                "hard_conflicts": conflicts, "insufficient_evidence": insufficient})
    # An incomplete duplicate cannot erase an explicit contradiction for the same listing.
    plausible_ids.difference_update(contradicted_ids)
    if diagnostics is not None:
        for report in diagnostics[report_start:]:
            if report["place_id"] in contradicted_ids and not report["hard_conflicts"]:
                report["hard_conflicts"].append("contradictory evidence for the same Place ID")
                report["compatible"] = report["plausible"] = False
    component_ids = {part: ids - contradicted_ids for part, ids in component_ids.items()
                     if ids - contradicted_ids}
    if len(component_ids) >= 2:
        component_places = set.union(*component_ids.values())
        if len(component_places) >= 2:
            plausible_ids.update(component_places)
    if len(plausible_ids) == 1:
        place_id = next(iter(plausible_ids))
        if place_id in links:
            status, confidence = links[place_id]
            return status, place_id, [], confidence
    status = "ambiguous" if len(plausible_ids) > 1 else "unmatched"
    return status, None, sorted(plausible_ids), None


def match_candidate(seller: dict, candidates: list[dict], location_inventory: dict, *,
                    diagnostics: list[dict] | None = None) -> tuple[str, str | None, list[str]]:
    """Expose the original three-field decision to existing callers and debugging tools."""
    status, place_id, ids, _ = decide_candidate(seller, candidates, location_inventory,
                                                diagnostics=diagnostics)
    return status, place_id, ids
