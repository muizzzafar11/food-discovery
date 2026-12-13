import os

import httpx
from dotenv import load_dotenv

load_dotenv()


def search_youtube(query, max_results=10):
    api_key = os.getenv("YOUTUBE_API_KEY")

    if not api_key:
        raise ValueError("YouTube API key not found")

    url = "https://www.googleapis.com/youtube/v3/search"

    params = {
        "part": "snippet",
        "q": query,
        "type": "video",
        "videoDuration": "short",
        "maxResults": max_results,
        "regionCode": "CA",
        "key": api_key
    }

    response = httpx.get(url, params=params, timeout=30)
    response.raise_for_status()

    return response.json()["items"]


def get_video_details(video_ids):
    api_key = os.getenv("YOUTUBE_API_KEY")

    if not api_key:
        raise ValueError("YouTube API key not found")

    url = "https://www.googleapis.com/youtube/v3/videos"

    videos = []

    for i in range(0, len(video_ids), 50):
        batch = video_ids[i:i + 50]

        params = {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(batch),
            "key": api_key
        }

        response = httpx.get(url, params=params, timeout=30)
        response.raise_for_status()

        videos.extend(response.json()["items"])

    return videos