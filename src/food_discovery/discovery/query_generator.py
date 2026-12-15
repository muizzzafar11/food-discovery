from unicodedata import normalize


def get_default_city(inventories):
    locations = inventories["master_location_inventory.json"]
    default_city_id = locations["default_city_id"]

    for location in locations["locations"]:
        if location["id"] == default_city_id:
            return location["name"]

    raise ValueError("Default city not found")



def generate_food_queries(inventories):
    city = get_default_city(inventories)
    foods = inventories["master_food_inventory.json"]

    queries = []

    for food in foods["items"]:
        query = f"{food['name']} {city}"
        queries.append(query)

    return queries



def generate_seller_queries(inventories):
    city = get_default_city(inventories)
    sellers = inventories["master_seller_inventory.json"]

    queries = []

    for seller in sellers["seller_types"]:
        query = f"{city} {seller['name']}"
        queries.append(query)

    return queries



def generate_broad_queries(inventories):
    keywords = inventories["master_keyword_inventory.json"]

    city = get_default_city(inventories)

    groups = {
        group["id"]: group["terms"]
        for group in keywords["keyword_groups"]
    }

    queries = []

    for template in keywords["query_templates"]:
        if template["mode"] != "broad":
            continue

        if "{area}" in template["pattern"]:
            continue

        terms = groups[template["keyword_group_id"]][template["language"]]

        for term in terms:
            query = template["pattern"].format(city=city, keyword=term)

            if query not in queries:
                queries.append(query)

    return queries


def generate_instagram_hashtags(inventories, mode="broad"):
    city = get_default_city(inventories)
    generators = {"broad": generate_broad_queries, "food": generate_food_queries,
                  "seller": generate_seller_queries}
    queries = generators[mode](inventories)
    if mode == "broad":
        city_id = inventories["master_location_inventory.json"]["default_city_id"]
        for seed in inventories["master_keyword_inventory.json"].get("hashtag_seeds", []):
            if seed["location_id"] == city_id:
                queries.extend(seed["tags"])
    if mode == "food":
        queries = [f"{city} {query.removesuffix(f' {city}')}" for query in queries]
        queries.extend(f"{city} {category['name']}"
                       for category in inventories["master_food_inventory.json"]["categories"])
    hashtags = {}
    for query in queries:
        tag = "".join(c for c in normalize("NFC", query.lower()) if c.isalnum() or c == "_")
        if any(c.isalnum() for c in tag):
            hashtags[tag] = None
    return list(hashtags)
