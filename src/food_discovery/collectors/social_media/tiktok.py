"""Public TikTok video metadata from the Clockworks Apify Actor."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
import re
from urllib.parse import urlsplit

from food_discovery.collectors import apify
from food_discovery.collectors.social_config import DEFAULT_LIMIT, discovery_term
from food_discovery.storage.social_raw import merge_records, optional_text, string_id

ACTOR = apify.TIKTOK_ACTOR
RAW_PATH = Path("data/raw/tiktok.json")
OMIT = ("commentsDatasetUrl", "commentsDatasetURL", "followDatasetUrl", "mediaUrls", "slideshowImageLinks",
        "downloadAddr", "playAddr", "playUrl", "transcriptionLink")
METADATA_OPTIONS = dict(shouldDownloadVideos=False, shouldDownloadCovers=False, shouldDownloadSlideshowImages=False,
                        shouldDownloadAvatars=False, shouldDownloadMusicCovers=False,
                        downloadSubtitlesOptions="NEVER_DOWNLOAD_SUBTITLES", aiVideoDescription=False,
                        aiVideoSummary=False, commentsPerPost=0, topLevelCommentsPerPost=0, maxRepliesPerComment=0,
                        maxFollowersPerProfile=0, maxFollowingPerProfile=0)


def actor_input(*, hashtag=None, query=None, limit=None, url=None):
    if url is not None:
        canonical = public_url(url)
        if hashtag is not None or query is not None or not canonical:
            raise ValueError("Provide one full public TikTok video URL.")
        if limit is not None and limit != 1:
            raise ValueError("A video URL selects one post. Omit --limit or use 1.")
        return dict(METADATA_OPTIONS, resultsPerPage=1, postURLs=[canonical], scrapeRelatedVideos=False)
    limit = DEFAULT_LIMIT if limit is None else limit
    method, term = discovery_term(hashtag, query, limit)
    if limit > 1000000:
        raise ValueError("--limit must be at most 1000000 for the TikTok Actor")
    inputs = dict(METADATA_OPTIONS, resultsPerPage=limit)
    if method == "keyword":
        inputs.update(searchQueries=[term], searchSection="/video")
    else:
        inputs["hashtags"] = [term]
    return inputs


def query_details(inputs):
    if "postURLs" in inputs:
        return "url", inputs["postURLs"][0], inputs["resultsPerPage"]
    method = "keyword" if "searchQueries" in inputs else "hashtag"
    return method, inputs.get("searchQueries", inputs.get("hashtags"))[0], inputs["resultsPerPage"]


def public_url(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https" or url.netloc.lower() not in {"tiktok.com", "www.tiktok.com"}:
        return None
    if re.fullmatch(r"/@[A-Za-z0-9._]+/video/[0-9]+/?", url.path):
        return f"https://www.tiktok.com{url.path.rstrip('/')}"
    return None


def published_at(iso, epoch):
    try:
        if iso:
            return apify.utc_datetime(iso, "TikTok publication timestamp").isoformat()
        if type(epoch) is int or isinstance(epoch, str) and epoch.isascii() and epoch.isdecimal():
            return datetime.fromtimestamp(int(epoch), UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def standardize_video(record):
    if not isinstance(record, dict) or record.get("error"):
        return None
    source_id = string_id(record.get("id"))
    url = public_url(record.get("webVideoUrl"))
    if not source_id or not url or not url.endswith(f"/{source_id}"):
        return None
    author = record.get("authorMeta")
    author = author if isinstance(author, dict) else {}
    if author.get("privateAccount") is True:
        return None
    video = record.get("videoMeta")
    location = record.get("locationMeta")
    return dict(source="tiktok", provider="apify", source_id=source_id, content_type="video", url=url, title=None,
                description=optional_text(record.get("text")), author=optional_text(author.get("name")),
                author_id=string_id(author.get("id")), published_at=published_at(record.get("createTimeISO"),
                                                                              record.get("createTime")),
                thumbnail_url=optional_text(video.get("coverUrl")) if isinstance(video, dict) else None,
                location_name=optional_text(location.get("locationName")) if isinstance(location, dict) else None)


def aliases(row):
    return {row["source_id"]}


def merge_videos(records, run_id, inputs):
    method, query, _ = query_details(inputs)
    return merge_records(RAW_PATH, "tiktok", records, standardize_video, aliases,
                         dict(actor=ACTOR, run_id=run_id, method=method, query=query), omit=OMIT)


def preview(inputs):
    _, cap, _ = apify.settings()
    method, query, limit = query_details(inputs)
    print(f"Source tiktok | provider apify | Actor {ACTOR}")
    print(f"Discovery method {method} | query {query} | requested {limit}")
    print(f"Actor input {json.dumps(inputs, ensure_ascii=False)}")
    print(f"Configured maximum run cost USD {cap}. Live collection requires a verified provider cap.")
    print("Reviewed public Actor minimum USD 0.50. The default USD 0.25 cap blocks live runs.")
    low, high = limit * Decimal("0.0017"), limit * Decimal("0.0037")
    print(f"Estimated result events USD {low}–{high}, plus possible USD 0.001 startup (estimate only)")
    apify.report(cached_only=True)
