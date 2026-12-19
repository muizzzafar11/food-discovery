import json

from uuid import uuid5, NAMESPACE_URL

from food_discovery.mapping.inventory_mapper import normalize


def get_seller_key(seller):
    name = seller["name"]
    location_id = seller["mapped_location"]["location_id"]

    if not name or not location_id:
        return None

    normalized_name = normalize(name)

    if not normalized_name:
        return None

    return normalized_name, location_id


def get_address_key(seller):
    address = seller["address"]

    if not address or "@" in address or "instagram.com/" in address.casefold():
        return None

    return normalize(address) or None


def group_sellers(records):
    groups = {}
    unresolved = []

    for record in records:
        seller = record["seller"]
        key = get_seller_key(seller)

        if key is None:
            unresolved.append({
                **record,
                "reason": "missing_identity"
            })
            continue

        groups.setdefault(key, []).append(record)

    resolved_groups = []

    for records in groups.values():
        address_groups = {}
        missing_addresses = []

        for record in records:
            address = get_address_key(record["seller"])

            if address:
                address_groups.setdefault(
                    address, []
                ).append(record)

            else:
                missing_addresses.append(record)

        if len(address_groups) == 0:
            resolved_groups.append(missing_addresses)

        elif len(address_groups) == 1:
            group = next(iter(address_groups.values()))
            group.extend(missing_addresses)
            resolved_groups.append(group)

        else:
            resolved_groups.extend(address_groups.values())

            for record in missing_addresses:
                unresolved.append({
                    **record,
                    "reason": "ambiguous_address"
                })

    return resolved_groups, unresolved


def generate_seller_id(group):
    seller = group[0]["seller"]
    normalized_name, location_id = get_seller_key(seller)

    addresses = {
        get_address_key(record["seller"])
        for record in group
        if get_address_key(record["seller"])
    }

    address = next(iter(addresses), None)

    identity = json.dumps(
        [
            "food-discovery",
            normalized_name,
            location_id,
            address
        ],
        ensure_ascii=False
    )

    return str(uuid5(NAMESPACE_URL, identity))


def aggregate_seller(group):
    first_seller = group[0]["seller"]

    normalized_name, location_id = get_seller_key(
        first_seller
    )

    names = set()
    addresses = set()
    seller_type_ids = set()
    food_ids = set()
    category_ids = set()
    food_names = set()
    cuisines = set()
    dietary_attributes = set()
    source_references = set()

    for record in group:
        seller = record["seller"]

        names.add(seller["name"])

        if get_address_key(seller):
            addresses.add(seller["address"])

        seller_type_id = (
            seller["mapped_seller_type"]["seller_type_id"]
        )

        if seller_type_id:
            seller_type_ids.add(seller_type_id)

        for food in seller["mapped_food_items"]:
            food_names.add(food["raw_name"])

            if food["food_id"]:
                food_ids.add(food["food_id"])

            if food["category_id"]:
                category_ids.add(food["category_id"])

        if seller["cuisine"]:
            cuisines.add(seller["cuisine"])

        dietary_attributes.update(
            seller["dietary_attributes"]
        )

        source_references.add((
            record["source"],
            record["source_id"]
        ))

    from food_discovery.resolution.seller_candidates import handle_evidence
    handles = [h for mention in group for h in handle_evidence(mention["seller"], mention["source"])]
    return {
        "reported_handles": handles,
        "seller_id": generate_seller_id(group),
        "name": sorted(names, key=lambda name: (
            name.casefold(), name
        ))[0],
        "normalized_name": normalized_name,
        "name_variations": sorted(names),
        "location_id": location_id,
        "addresses": sorted(addresses),
        "seller_type_ids": sorted(seller_type_ids),
        "food_names": sorted(food_names),
        "food_ids": sorted(food_ids),
        "category_ids": sorted(category_ids),
        "cuisines": sorted(cuisines),
        "reported_dietary_attributes": sorted(
            dietary_attributes
        ),
        "identity_status": "provisional",
        "mention_count": len(group),
        "source_count": len(source_references),
        "source_references": [
            {
                "source": source,
                "source_id": source_id
            }
            for source, source_id
            in sorted(source_references)
        ],
        "mentions": group
    }


def resolve_sellers(records):
    groups, unresolved = group_sellers(records)

    sellers = [
        aggregate_seller(group)
        for group in groups
    ]

    sellers.sort(key=lambda seller: seller["seller_id"])

    return sellers, unresolved
