import json
from pathlib import Path
from datetime import datetime, timezone

from food_discovery.collectors.social_media.youtube import search_youtube

from food_discovery.collectors.social_media.youtube import (
    search_youtube,
    get_video_details
)


def collect_youtube(queries):
    videos = {}

    for query in queries:
        print(f"Searching: {query}")

        results = search_youtube(query)

        for video in results:
            video_id = video["id"]["videoId"]
            videos[video_id] = video

    print(f"Unique videos: {len(videos)}")

    details = get_video_details(list(videos.keys()))

    print(f"Retrieved details for {len(details)} videos")

    return details


def save_results(videos):
    path = Path("data/raw/youtube.json")
    path.parent.mkdir(parents=True, exist_ok=True)

    data = {
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "source": "youtube",
        "videos": videos
    }

    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)

    print(f"Saved {len(videos)} videos to {path}")