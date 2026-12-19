import re


def normalize(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


PLURALS = {"cookies":"cookie", "biscuits":"biscuit", "brownies":"brownie", "sandwiches":"sandwich",
           "cannolis":"cannoli", "shawarmas":"shawarma", "tiramisus":"tiramisu", "plates":"plate",
           "rangoons":"rangoon", "platters":"platter", "shanks":"shank"}


def food_term(value):
    from food_discovery.matching.normalization import tokenize
    return " ".join(PLURALS.get(token, token) for token in tokenize(value))


def map_food(value, inventory):
    observation = value if isinstance(value, dict) else {}
    name = observation.get("name", value)
    text = food_term(name)
    # The position of “mixed” is interchangeable only in this documented serving form.
    compound = re.fullmatch(r"(beef and chicken|chicken and beef) mixed shawarma plate", text)
    ordered = f"mixed {compound[1]} shawarma plate" if compound else None
    description = food_term(observation.get("description") or "")

    result = {
        **observation,
        "raw_name": name,
        "food_id": None,
        "category_id": None,
        "match_type": "unmatched"
    }

    exact = {}
    reordered = {}
    phrases = {}

    for item in inventory["items"]:
        terms = [item["name"], *item["aliases"]]

        for term in terms:
            key = food_term(term)

            if not key:
                continue

            if text == key:
                exact[item["id"]] = item

            elif ordered == key:
                reordered[item["id"]] = item

            elif text.endswith(" " + key) and not any(word in text.split() for word in ("with","avec","and","et","or","ou")):
                phrases.setdefault(key, []).append(item)

    if exact:
        matches = exact
        match_type = "exact_or_alias"

    elif reordered:
        matches = reordered
        match_type = "compound"

    else:
        for category in inventory["categories"]:
            if text == food_term(category["name"]):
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

        if match_type == "exact_or_alias":
            result["match_reason"] = "canonical_name" if normalize(name) == normalize(item["name"]) else "alias_or_normalized_form"
        elif match_type == "compound":
            result["match_reason"] = "approved_modifier_order"
        else:
            result["match_reason"] = "specific_dish_suffix"
        result["food_id"] = item["id"]
        result["category_id"] = item["category_id"]
        result["match_type"] = match_type

    elif len(matches) > 1:
        result["match_type"] = "ambiguous"

    elif description and observation.get("evidence"):
        # Use the observation's description only for narrowly supported product forms.
        targets = {
            "mixed plate": ("beef and chicken shawarma", "mixed_shawarma_plate"),
            "no pork special": ("sandwich", "sandwiches"),
            "death by chocolate": ("ice cream", "ice_cream"),
            "nimo": ("ice cream", "ice_cream"),
            "confetti": ("cookie", "cookie"),
            "reese s": ("cookie", "cookie"),
            "triple chocolate": ("cookie", "cookie"),
            "chocolate chunk": ("cookie", "cookie"),
            "ginger molasses": ("stuffed cookie", "stuffed_cookie"),
            "candy cane surprise": ("stuffed cookie", "stuffed_cookie"),
        }
        required, target = targets.get(text, (None, None))
        if required and f" {required} " in f" {description} ":
            item = next((i for i in inventory["items"] if i["id"] == target), None)
            if item:
                result.update(food_id=target, category_id=item["category_id"],
                              match_type="context", match_reason="reported_dish_description")
            elif target in {c["id"] for c in inventory["categories"]}:
                result.update(category_id=target, match_type="category", match_reason="reported_dish_description")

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