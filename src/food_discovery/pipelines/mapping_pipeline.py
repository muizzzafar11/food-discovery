import json
from pathlib import Path
from datetime import datetime, timezone

from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.mapping.inventory_mapper import (
    map_food,
    map_seller_type,
    map_location,
    map_event_location
)


def run_mapping_pipeline(source, *, data_directory=Path("data")):
    inventories = load_inventories()

    food_inventory = inventories["master_food_inventory.json"]
    seller_inventory = inventories["master_seller_inventory.json"]
    location_inventory = inventories["master_location_inventory.json"]

    input_path = data_directory / "extracted" / f"{source}.json"
    output_path = data_directory / "mapped" / f"{source}.json"

    with open(input_path, encoding="utf-8") as file:
        data = json.load(file)

    from food_discovery.database.freshness import mapping_revision

    data["mapping_revision"] = mapping_revision()
    for video in data["videos"]:

        for seller in video["sellers"]:

            seller["mapped_food_items"] = [
                map_food(food, food_inventory)
                for food in seller["food_items"]
            ]

            seller["mapped_seller_type"] = map_seller_type(
                seller["type"],
                seller_inventory
            )

            seller["mapped_location"] = map_location(
                seller["city"],
                location_inventory
            )

        video["mapped_unassigned_food_items"] = [
            map_food(food, food_inventory)
            for food in video["unassigned_food_items"]
        ]

        for event in video["events"]:
            event["mapped_location"] = map_event_location(
                event["location"],
                location_inventory
            )

    if output_path.exists():
        previous = json.loads(output_path.read_text())
        previous.pop("mapped_at", None)
        if previous == data:
            print(f"Skip mapping save for {source}: unchanged mapped observations")
            return data
    data["mapped_at"] = datetime.now(timezone.utc).isoformat()

    output_path.parent.mkdir(parents=True, exist_ok=True)

    temp_path = output_path.with_suffix(".tmp")

    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)

    temp_path.replace(output_path)

    print(f"Mapped videos: {len(data['videos'])}")
    print(f"Results saved to {output_path}")

    return data