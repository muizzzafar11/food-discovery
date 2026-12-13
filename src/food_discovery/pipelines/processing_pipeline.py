import json
from pathlib import Path

from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.preprocessing.relevance_filter import check_relevance
from food_discovery.preprocessing.standardizer import standardize_youtube
from food_discovery.preprocessing.text_cleaner import clean_content


def process_youtube():
    with open("data/raw/youtube.json", encoding="utf-8") as file:
        data = json.load(file)

    standardized = []
    inventories = load_inventories()

    for video in data["videos"]:
        content = standardize_youtube(video)
        content = clean_content(content)

        content["relevance"] = check_relevance(content, inventories)

        standardized.append(content)

    path = Path("data/processed/youtube.json")
    path.parent.mkdir(parents=True, exist_ok=True)

    output = {
        "source": "youtube",
        "collected_at": data["collected_at"],
        "videos": standardized
    }

    with open(path, "w", encoding="utf-8") as file:
        json.dump(output, file, indent=4, ensure_ascii=False)

    print(f"Processed {len(standardized)} videos")