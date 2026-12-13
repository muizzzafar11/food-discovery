import os
from pathlib import Path

INVENTORY_FILES = [
    'master_food_inventory.json',
    'master_keyword_inventory.json',
    'master_location_inventory.json',
    'master_seller_inventory.json',
    'master_source_inventory.json',
]

def inventory_directory():
    return Path(os.getenv("FOOD_DISCOVERY_INVENTORY_DIR", "inventory")).expanduser().resolve()