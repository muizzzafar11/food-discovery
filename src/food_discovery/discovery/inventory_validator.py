from food_discovery.discovery.creator_inventory import CREATOR_FILE, EMPTY, SOURCES, validate_manual


def validate_ids(items):
    ids = [item["id"] for item in items]

    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate IDs found")

    return set(ids)


def validate_references(items, field, valid_ids):
    for item in items:
        reference = item[field]

        if reference is not None and reference not in valid_ids:
            raise ValueError(f"Invalid {field}: {reference}")


def validate_inventories(inventories):
    food = inventories["master_food_inventory.json"]
    location = inventories["master_location_inventory.json"]
    source = inventories["master_source_inventory.json"]
    seller = inventories["master_seller_inventory.json"]
    keyword = inventories["master_keyword_inventory.json"]

    category_ids = validate_ids(food["categories"])
    food_ids = validate_ids(food["items"])
    location_ids = validate_ids(location["locations"])
    seller_ids = validate_ids(seller["seller_types"])
    keyword_ids = validate_ids(keyword["keyword_groups"])

    source_ids = validate_ids(source["sources"])
    validate_manual(inventories.get(CREATOR_FILE, EMPTY), source_ids.intersection(SOURCES))
    validate_ids(keyword["query_templates"])
    validate_ids(seller["content_actor_roles"])

    validate_references(food["items"], "category_id", category_ids)
    validate_references(food["items"], "parent_item_id", food_ids)
    validate_references(location["locations"], "parent_id", location_ids)
    validate_references(seller["seller_types"], "parent_type_id", seller_ids)
    validate_references(keyword["query_templates"], "keyword_group_id", keyword_ids)
    validate_references(keyword["hashtag_seeds"], "location_id", location_ids)

    for item in source["sources"]:
        for seller_id in item["seller_type_ids"]:
            if seller_id not in seller_ids:
                raise ValueError(f"Invalid seller type: {seller_id}")

    print("All inventories are valid")