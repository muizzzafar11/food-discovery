import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

from food_discovery.core.api_usage import exclusive_lock, reserve_usage, write_json_atomic
from food_discovery.storage.social_raw import permitted_metadata

load_dotenv()
RAW_PATH = Path("data/raw/youtube.json")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
UPLOAD_DURATION = re.compile(r"P(?:(\d{1,9})D)?(?:T(?:(\d{1,9})H)?(?:(\d{1,9})M)?(?:(\d{1,9})S)?)?")
SHORT_MAX_SECONDS = 240


def list_items(resource, params):
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise ValueError("YouTube API key not found")
    operation = "search" if resource == "search" else "read"
    if not reserve_usage("youtube", operation):
        raise ValueError(f"YouTube {operation} quota exhausted")
    try:
        response = httpx.get(f"https://www.googleapis.com/youtube/v3/{resource}",
                             params=dict(params, key=key), timeout=30)
    except httpx.HTTPError:
        raise ValueError(f"YouTube {resource} request failed") from None
    if response.status_code >= 400:
        raise ValueError(f"YouTube {resource} returned HTTP {response.status_code}")
    try:
        value = response.json()
    except ValueError:
        raise ValueError(f"YouTube {resource} returned invalid JSON") from None
    if not isinstance(value, dict) or not isinstance(value.get("items"), list) or value.get("error"):
        raise ValueError(f"YouTube {resource} returned invalid results")
    return value


def search_youtube(query, max_results=10):
    return list_items("search", dict(part="snippet", q=query, type="video",
                                    videoDuration="short", maxResults=max_results, regionCode="CA"))["items"]


def get_video_details(video_ids):
    videos = []
    for start in range(0, len(video_ids), 50):
        batch = video_ids[start:start + 50]
        videos.extend(list_items("videos", dict(part="snippet,statistics,contentDetails",
                                                id=",".join(batch)))["items"])
    return videos


def channel_uploads(channel_id, limit):
    channels = list_items("channels", dict(part="contentDetails", id=channel_id))["items"]
    if not channels:
        raise ValueError("YouTube channel is unavailable")
    try:
        channel, = channels
        if channel["id"] != channel_id:
            raise ValueError("YouTube returned a different channel ID")
        uploads = channel["contentDetails"]["relatedPlaylists"]["uploads"]
        if not isinstance(uploads, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uploads):
            raise ValueError("YouTube uploads playlist is invalid")
        page = list_items("playlistItems", dict(part="contentDetails", playlistId=uploads, maxResults=limit))
        if len(page["items"]) > limit:
            raise ValueError("YouTube exceeded the requested uploads window")
        ids = [row["contentDetails"]["videoId"] for row in page["items"]]
        if any(not isinstance(id_, str) or not VIDEO_ID.fullmatch(id_) for id_ in ids):
            raise ValueError("YouTube playlist contained an invalid video ID")
    except (KeyError, TypeError, AttributeError):
        raise ValueError("YouTube channel or uploads playlist response is invalid") from None

    videos = get_video_details(list(dict.fromkeys(ids)))
    valid, filtered, invalid = [], 0, 0
    found = set()
    for row in videos:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] not in ids:
            raise ValueError("YouTube returned a video outside the selected uploads window")
        found.add(row["id"])
        snippet = row.get("snippet")
        if not isinstance(snippet, dict) or snippet.get("channelId") != channel_id:
            raise ValueError("YouTube returned content with an unexpected channel ID")
        details = row.get("contentDetails")
        duration = details.get("duration") if isinstance(details, dict) else None
        parts = UPLOAD_DURATION.fullmatch(duration) if isinstance(duration, str) else None
        if not parts or not any(parts.groups()):
            invalid += 1
            continue
        days, hours, minutes, seconds = (int(value or 0) for value in parts.groups())
        if 0 < days * 86400 + hours * 3600 + minutes * 60 + seconds < SHORT_MAX_SECONDS:
            valid.append(row)
        else:
            filtered += 1
    invalid += len(set(ids) - found)
    return valid, len(ids), filtered, invalid, bool(page.get("nextPageToken") or len(ids) >= limit)


def merge_videos(videos, provenance=None):
    counts = dict(new=0, existing=0, duplicates=0)
    if not videos:
        return counts
    collected = datetime.now(UTC).isoformat()
    with exclusive_lock(RAW_PATH):
        artifact = (json.loads(RAW_PATH.read_text(encoding="utf-8")) if RAW_PATH.exists()
                    else {"source": "youtube", "videos": []})
        if artifact.get("source", "youtube") != "youtube" or not isinstance(artifact.get("videos"), list):
            raise ValueError("Invalid YouTube raw artifact")
        stored = {}
        for row in artifact["videos"]:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                raise ValueError("Invalid existing YouTube record identity")
            stored[row["id"]] = row
        seen = set()
        changed = False
        for row in videos:
            row = permitted_metadata(row)
            source_id = row["id"]
            if source_id in seen:
                counts["duplicates"] += 1
            elif source_id in stored:
                counts["existing"] += 1
                current = stored[source_id]
                if provenance and current.get("snippet", {}).get("channelId") != provenance["author_id"]:
                    raise ValueError("Existing YouTube content belongs to a different creator ID")
                if (provenance and (current.get("collection") or {}).get("method") != "creator"
                        and "creator_collection" not in current):
                    current["creator_collection"] = dict(provenance, collected_at=collected)
                    changed = True
            else:
                if provenance:
                    row["collection"] = dict(provenance, collected_at=collected)
                artifact["videos"].append(row)
                counts["new"] += 1
            seen.add(source_id)
        if changed or counts["new"]:
            artifact["collected_at"] = collected
            write_json_atomic(RAW_PATH, artifact)
    return counts
