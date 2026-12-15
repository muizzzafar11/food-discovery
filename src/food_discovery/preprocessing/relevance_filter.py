import re


def get_terms(items):
    terms = set()

    for item in items:
        terms.add(item["name"].lower())

        for alias in item.get("aliases", []):
            terms.add(alias.lower())

    return terms


def get_food_terms(inventories):
    food = inventories["master_food_inventory.json"]

    return get_terms(food["items"])


def get_category_terms(inventories):
    food = inventories["master_food_inventory.json"]

    return get_terms(food["categories"])


def get_seller_terms(inventories):
    sellers = inventories["master_seller_inventory.json"]

    return get_terms(sellers["seller_types"])


def get_keyword_terms(inventories):
    keywords = inventories["master_keyword_inventory.json"]

    groups = {}

    for group in keywords["keyword_groups"]:
        terms = set()

        for language_terms in group["terms"].values():
            for term in language_terms:
                terms.add(term.lower())

        groups[group["id"]] = terms

    return groups


def get_location_terms(inventories):
    inventory = inventories["master_location_inventory.json"]

    locations = inventory["locations"]
    city_id = inventory["default_city_id"]

    location_ids = {city_id}

    while True:
        previous_count = len(location_ids)

        for location in locations:
            if location["parent_id"] in location_ids:
                location_ids.add(location["id"])

        if len(location_ids) == previous_count:
            break

    selected_locations = []

    for location in locations:
        if location["id"] in location_ids:
            selected_locations.append(location)

    return get_terms(selected_locations)


def match_terms(text, terms):
    matches = []

    for term in sorted(terms):
        if term and re.search(rf"\b{re.escape(term)}\b", text):
            matches.append(term)

    return matches


def check_relevance(content, inventories):
    text = " ".join(content.get(key) or "" for key in ("title", "description")).lower()

    matched_foods = match_terms(text, get_food_terms(inventories))

    matched_categories = match_terms(
        text, get_category_terms(inventories)
    )

    matched_sellers = match_terms(
        text, get_seller_terms(inventories)
    )

    matched_locations = match_terms(
        f"{text} {content.get('location_name') or ''}".lower(), get_location_terms(inventories)
    )

    matched_keywords = {}

    for group_id, terms in get_keyword_terms(inventories).items():
        matched_keywords[group_id] = match_terms(text, terms)

    food_match = bool(
        matched_foods
        or matched_categories
        or matched_sellers
        or matched_keywords.get("general_food")
    )

    location_match = bool(matched_locations)

    if food_match and location_match:
        status = "relevant"
    else:
        status = "uncertain"

    return {
        "status": status,
        "matched_foods": matched_foods,
        "matched_categories": matched_categories,
        "matched_sellers": matched_sellers,
        "matched_locations": matched_locations,
        "matched_keywords": matched_keywords
    }
