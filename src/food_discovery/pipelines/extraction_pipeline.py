
import json
from pathlib import Path
from datetime import datetime, timezone

from food_discovery.extraction.ai_extractor import extract_food_data
from food_discovery.validation.extraction_validator import validate_extraction


def run_extraction_pipeline(
    source,
    force=False,
    source_ids=None,
    batch_size=30
):
    if type(batch_size) is not int or batch_size <= 0:
        raise ValueError("Batch size must be a positive integer")

    input_path = Path(f"data/processed/{source}.json")
    output_path = Path(f"data/extracted/{source}.json")

    with open(input_path, encoding="utf-8") as file:
        data = json.load(file)

    existing_videos = {}

    if output_path.exists():
        with open(output_path, encoding="utf-8") as file:
            existing_data = json.load(file)

        existing_videos = {
            video["source_id"]: video
            for video in existing_data["videos"]
        }

    videos = []

    for video in data["videos"]:
        video_id = video["source_id"]

        if video["relevance"]["status"] not in ("relevant", "uncertain"):
            continue

        if source_ids is not None:
            if video_id not in source_ids:
                continue
        elif not force and video_id in existing_videos:
            continue

        videos.append({
            "source_id": video_id,
            "title": video["title"],
            "description": video["description"]
        })

    print(f"Previously extracted videos: {len(existing_videos)}")
    print(f"Videos requiring extraction: {len(videos)}")

    if not videos:
        print("No videos to extract.")
        return

    total_batches = (len(videos) + batch_size - 1) // batch_size

    print(f"Batch size: {batch_size}")
    print(f"Total batches: {total_batches}")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    for i in range(0, len(videos), batch_size):
        batch = videos[i:i + batch_size]
        batch_number = i // batch_size + 1

        print(f"\nProcessing batch {batch_number}/{total_batches}")
        print(f"Videos in batch: {len(batch)}")

        result = extract_food_data(batch)

        validate_extraction(batch, result["videos"])

        for video in result["videos"]:
            existing_videos[video["source_id"]] = video

        output = {
            "source": source,
            "extracted_at": datetime.now(timezone.utc).isoformat(),
            "videos": list(existing_videos.values())
        }

        temp_path = output_path.with_suffix(".tmp")

        with open(temp_path, "w", encoding="utf-8") as file:
            json.dump(output, file, indent=4, ensure_ascii=False)

        temp_path.replace(output_path)

        print(f"Batch {batch_number} saved successfully")

    print(f"\nNewly extracted videos: {len(videos)}")
    print(f"Total extracted videos: {len(existing_videos)}")
    print(f"Results saved to {output_path}")

    return output
