import json
from pathlib import Path

from food_discovery.collectors.social_config import PROVIDERS
from food_discovery.collectors.social_media import instagram, tiktok
from food_discovery.core.api_usage import write_json_atomic
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.preprocessing.relevance_filter import check_relevance
from food_discovery.preprocessing.standardizer import standardize_youtube
from food_discovery.preprocessing.text_cleaner import clean_content


def process_youtube():
    process_source("youtube")


def process_source(source):
    """Process YouTube API rows or source-tagged standardized social records."""
    if source not in PROVIDERS:
        raise ValueError("Unknown content source")
    with open(f"data/raw/{source}.json", encoding="utf-8") as file:
        data = json.load(file)

    if data.get("source", "youtube") != source:
        raise ValueError("Raw artifact source mismatch")
    standardized = []
    inventories = load_inventories()
    seen = set()

    for video in data["videos"]:
        content = standardize_youtube(video) if source == "youtube" else video.copy()
        if content.get("source") != source or not isinstance(content.get("source_id"), str) or not content["source_id"]:
            raise ValueError("Invalid source identity")
        if source != "youtube" and content.get("provider") not in PROVIDERS[source]:
            raise ValueError("Invalid social record provider")
        if source in ("instagram", "tiktok"):
            identity = instagram.aliases(content) if source == "instagram" else tiktok.aliases(content)
            duplicate = bool(identity & seen)
            seen.update(identity)
            if duplicate:
                continue
        # The processed artifact retains source and collection provenance.
        from food_discovery.preprocessing.account_mentions import mentions
        if accounts := mentions(source,content):
            content["account_mentions"] = accounts
        content.pop("raw", None)
        content = clean_content(content)

        content["relevance"] = check_relevance(content, inventories)

        standardized.append(content)

    path = Path(f"data/processed/{source}.json")
    path.parent.mkdir(parents=True, exist_ok=True)

    from food_discovery.database.freshness import digest
    output = {
        "raw_sha256": digest(Path(f"data/raw/{source}.json")),
        "source": source,
        "collected_at": data["collected_at"],
        "videos": standardized
    }

    if path.exists() and json.loads(path.read_text()) == output:
        print(f"Skip processing save for {source}: unchanged content")
        return
    write_json_atomic(path, output)

    print(f"Processed {len(standardized)} videos")
