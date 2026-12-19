import json

from food_discovery.discovery.creator_inventory import CREATOR_FILE, EMPTY, read_optional
from food_discovery.core.config import INVENTORY_FILES, inventory_directory


def load_inventories():
    root = inventory_directory()
    inventories = {}

    for filename in INVENTORY_FILES:
        with open(root / filename, encoding="utf-8") as file:
            inventories[filename] = json.load(file)

    supplement = read_optional(root / "phase13_food_items.json", [])
    inventories["master_food_inventory.json"]["items"].extend(supplement)
    inventories[CREATOR_FILE] = read_optional(root / CREATOR_FILE, EMPTY)
    return inventories
