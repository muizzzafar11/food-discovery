import json

from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.mapping.inventory_mapper import map_location

inventories = load_inventories()

location_inventory = inventories["master_location_inventory.json"]

with open("data/extracted/youtube.json", encoding="utf-8") as file:
    data = json.load(file)

for video in data["videos"]:
    for seller in video["sellers"]:
        print(
            seller["name"],
            map_location(seller["city"], location_inventory)
        )