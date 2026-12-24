import json
from tempfile import NamedTemporaryFile
from pathlib import Path
from datetime import datetime, timezone

from food_discovery.resolution.seller_resolver import (
    resolve_sellers
)


def run_resolution_pipeline(*, data_directory=Path("data")):
    input_directory = data_directory / "mapped"
    output_path = data_directory / "resolved" / "sellers.json"

    input_paths = sorted(input_directory.glob("*.json"))

    if not input_paths:
        raise FileNotFoundError(
            "No mapped JSON files found in data/mapped"
        )

    records = []
    sources = set()
    seen_videos = set()

    for input_path in input_paths:
        with open(input_path, encoding="utf-8") as file:
            data = json.load(file)

        source = data["source"]
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"Invalid source in {input_path}")
        if not isinstance(data["videos"], list):
            raise ValueError(f"Expected a videos list in {input_path}")
        sources.add(source)

        for video in data["videos"]:
            source_id = video["source_id"]

            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError(f"Invalid source_id in {input_path}")
            if not isinstance(video["sellers"], list):
                raise ValueError(f"Expected a sellers list for {source_id} in {input_path}")

            video_key = source, source_id

            if video_key in seen_videos:
                raise ValueError(
                    f"Duplicate mapped content: {video_key}"
                )

            seen_videos.add(video_key)

            for index, seller in enumerate(video["sellers"]):
                records.append({
                    "source": source,
                    "source_id": source_id,
                    "seller_index": index,
                    "seller": seller
                })

    sellers, unresolved = resolve_sellers(records)

    resolved_mentions = sum(
        seller["mention_count"]
        for seller in sellers
    )

    if resolved_mentions + len(unresolved) != len(records):
        raise ValueError(
            "Seller mention count mismatch"
        )

    seller_ids = [
        seller["seller_id"]
        for seller in sellers
    ]

    if len(seller_ids) != len(set(seller_ids)):
        raise ValueError(
            "Duplicate resolved seller IDs"
        )

    from food_discovery.resolution.seller_candidates import candidates
    from food_discovery.core.config import inventory_directory
    path = inventory_directory() / "master_location_inventory.json"
    locations = json.loads(path.read_text())["locations"] if path.is_file() else []
    parents = {row["id"]: row["parent_id"] for row in locations}
    output = {
        "identity_candidates": candidates(sellers, parents),
        "resolved_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "sources": sorted(sources),
        "total_seller_mentions": len(records),
        "total_resolved_sellers": len(sellers),
        "total_resolved_mentions": resolved_mentions,
        "total_unresolved_mentions": len(unresolved),
        "sellers": sellers,
        "unresolved_sellers": unresolved
    }

    if output_path.exists():
        previous = json.loads(output_path.read_text())
        if dict(previous, resolved_at=output["resolved_at"]) == output:
            print("Skip resolution save: unchanged seller evidence")
            return previous
    output_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=output_path.parent,
        suffix=".tmp", delete=False
    ) as file:
        temp_path = Path(file.name)
        try:
            json.dump(output, file, indent=4, ensure_ascii=False)
            file.close()
            temp_path.replace(output_path)
        finally:
            temp_path.unlink(missing_ok=True)

    print(f"Mapped sources: {len(sources)}")
    print(f"Seller mentions: {len(records)}")
    print(f"Resolved sellers: {len(sellers)}")
    print(f"Resolved mentions: {resolved_mentions}")
    print(f"Unresolved mentions: {len(unresolved)}")
    print(f"Results saved to {output_path}")

    return output
