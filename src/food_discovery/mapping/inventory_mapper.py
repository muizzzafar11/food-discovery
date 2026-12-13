import re


def normalize(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def map_food(value, inventory):
    text = normalize(value)

    result = {
        "raw_name": value,
        "food_id": None,
        "category_id": None,
        "match_type": "unmatched"
    }

    exact = {}
    phrases = {}

    for item in inventory["items"]:
        terms = [item["name"], *item["aliases"]]

        for term in terms:
            key = normalize(term)

            if not key:
                continue

            if text == key:
                exact[item["id"]] = item

            elif f" {key} " in f" {text} ":
                phrases.setdefault(key, []).append(item)

    if exact:
        matches = exact
        match_type = "exact_or_alias"

    else:
        for category in inventory["categories"]:
            if text == normalize(category["name"]):
                result["category_id"] = category["id"]
                result["match_type"] = "category"
                return result

        matches = {}

        for key, items in phrases.items():
            if any(
                key != other and f" {key} " in f" {other} "
                for other in phrases
            ):
                continue

            for item in items:
                matches[item["id"]] = item

        match_type = "phrase"

    if len(matches) == 1:
        item = next(iter(matches.values()))

        result["food_id"] = item["id"]
        result["category_id"] = item["category_id"]
        result["match_type"] = match_type

    elif len(matches) > 1:
        result["match_type"] = "ambiguous"

    return result

def map_seller_type(value, inventory):
    result = {
        "raw_type": value,
        "seller_type_id": None,
        "match_type": "unmatched"
    }

    if not value:
        result["match_type"] = "missing"
        return result

    text = normalize(value)
    matches = set()

    for seller in inventory["seller_types"]:
        terms = [
            seller["id"],
            seller["name"],
            *seller["search_terms"]
        ]

        for term in terms:
            if text == normalize(term):
                matches.add(seller["id"])

    if len(matches) == 1:
        result["seller_type_id"] = next(iter(matches))
        result["match_type"] = "exact_or_search_term"

    elif len(matches) > 1:
        result["match_type"] = "ambiguous"

    return result

def map_location(value, inventory):
    result = {
        "raw_location": value,
        "location_id": None,
        "parent_location_id": None,
        "match_type": "unmatched"
    }

    if not value:
        result["match_type"] = "missing"
        return result

    text = normalize(value)
    matches = {}

    for location in inventory["locations"]:
        terms = [
            location["id"],
            location["name"],
            *location["aliases"]
        ]

        for term in terms:
            if text == normalize(term):
                matches[location["id"]] = location

    if len(matches) == 1:
        location = next(iter(matches.values()))

        result["location_id"] = location["id"]
        result["parent_location_id"] = location["parent_id"]
        result["match_type"] = "exact_or_alias"

    elif len(matches) > 1:
        result["match_type"] = "ambiguous"

    return result

def map_event_location(value, inventory):
    result = map_location(value, inventory)

    if result["match_type"] != "unmatched":
        return result

    matches = []

    for part in value.split(","):
        match = map_location(part.strip(), inventory)

        if match["location_id"]:
            matches.append(match)

    if len(matches) == 1:
        result = matches[0].copy()

    elif len(matches) == 2:
        first, second = matches

        if first["parent_location_id"] == second["location_id"]:
            result = first.copy()

        elif second["parent_location_id"] == first["location_id"]:
            result = second.copy()

        else:
            result["match_type"] = "ambiguous"
            return result

    elif len(matches) > 2:
        result["match_type"] = "ambiguous"
        return result

    if result["location_id"]:
        result["raw_location"] = value
        result["match_type"] = "component"

    return result