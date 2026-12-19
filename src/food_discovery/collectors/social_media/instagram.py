"""Metadata collection for public Instagram Reels via Apify."""

import json
import re
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from food_discovery.collectors import apify
from food_discovery.collectors.social_config import DEFAULT_LIMIT, discovery_term
from food_discovery.storage.social_raw import merge_records, optional_text, string_id

ACTOR = apify.INSTAGRAM_HASHTAG_ACTOR
RAW_PATH = Path("data/raw/instagram.json")
COMMENT_FIELDS = ("firstComment", "latestComments", "comments")

def actor_input(*, hashtag=None, query=None, limit=DEFAULT_LIMIT):
    mode, term = discovery_term(hashtag, query, limit)
    return {"hashtags": [term], "keywordSearch": mode == "keyword",
            "resultsType": "reels", "resultsLimit": limit}


def public_url(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https" or url.netloc.lower() not in {"instagram.com", "www.instagram.com"}:
        return None
    match = re.fullmatch(r"/(p|reel|reels)/([A-Za-z0-9_-]+)/?", url.path)
    if match:
        return match.groups()
    return None


def standardize_reel(record):
    """Accept the Actor's clips marker or a public Reel permalink as Reel evidence."""
    if not isinstance(record, dict) or record.get("error"):
        return None
    if record.get("isPrivate") is True or record.get("private") is True:
        return None
    link = public_url(record.get("url"))
    source_id = string_id(record.get("id"))
    if not link or not source_id or record.get("type") not in (None, "Video"):
        return None
    if record.get("productType") not in (None, "clips"):
        return None
    if record.get("productType") != "clips" and link[0] not in {"reel", "reels"}:
        return None
    timestamp = optional_text(record.get("timestamp"))
    if timestamp:
        try:
            apify.utc_datetime(timestamp, "Instagram timestamp")
        except ValueError:
            timestamp = None
    return {
        "source": "instagram", "provider": "apify", "source_id": source_id, "content_type": "reel",
        "url": record["url"], "title": None, "description": optional_text(record.get("caption")),
        "author": optional_text(record.get("ownerUsername")), "author_id": string_id(record.get("ownerId")),
        "published_at": timestamp, "thumbnail_url": optional_text(record.get("displayUrl")),
        "location_name": optional_text(record.get("locationName")),
    }


def creator_reel(record):
    """Validate Reel Scraper output without changing the hashtag adapter."""
    if not isinstance(record, dict):
        return None, "malformed_record"
    if record.get("error"):
        return None, "provider_error_record"
    if record.get("isPrivate") is True or record.get("private") is True:
        return None, "unavailable_content"

    media_id, pk = string_id(record.get("id")), string_id(record.get("pk"))
    if media_id and pk and media_id != pk:
        return None, "malformed_record"
    if not (media_id or pk):
        return None, "missing_content_id"
    short_code = record.get("shortCode")
    if not isinstance(short_code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", short_code):
        short_code = None
    url = record.get("url")
    link = public_url(url)
    if link is None and not url and short_code and record.get("productType") == "clips":
        link = ("reel", short_code)
    if link is None:
        return None, "missing_content_url"
    if short_code and short_code != link[1]:
        return None, "malformed_record"
    kind, code = link
    canonical_url = f"https://www.instagram.com/{kind}/{code}/"
    content = standardize_reel(dict(record, id=media_id or pk, url=canonical_url))
    if content is None:
        return None, "unsupported_content_type"
    return content, None


def aliases(row):
    keys = {("id", row["source_id"])}
    link = public_url(row.get("url"))
    if link:
        keys.add(("shortcode", link[1]))
    raw = row.get("raw")
    code = raw.get("shortCode") if isinstance(raw, dict) else row.get("shortCode")
    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]+", code):
        keys.add(("shortcode", code))
    return keys


def query_details(inputs):
    return ("keyword" if inputs["keywordSearch"] else "hashtag",
            inputs["hashtags"][0], inputs["resultsLimit"])


def merge_reels(records, run_id, inputs):
    method, query, _ = query_details(inputs)
    return merge_records(RAW_PATH, "instagram", records, standardize_reel, aliases,
                         dict(actor=ACTOR, run_id=run_id, method=method, query=query), omit=COMMENT_FIELDS)


def preview(inputs):
    _, cap, _ = apify.settings()
    method, query, limit = query_details(inputs)
    print(f"Source instagram | provider apify | Actor {ACTOR}")
    print(f"Discovery method {method} | query {query} | requested {limit}")
    print(f"Actor input {json.dumps(inputs, ensure_ascii=False)}")
    print(f"Configured maximum run cost USD {cap}")
    low = inputs["resultsLimit"] * Decimal("0.0019")
    high = inputs["resultsLimit"] * Decimal("0.0026")
    print(f"Estimated USD {low}–{high} if every requested result is billed at published rates (estimate only)")
    try:
        ledger = apify.load()
    except (ValueError, OSError):
        print("Cached Apify budget unavailable due to a ledger error")
        return
    snapshot = apify.latest_snapshot(ledger)
    if snapshot:
        funds = apify.balance(ledger, snapshot)
        print(f"STALE cached budget from {snapshot['synced']}; cached available USD {funds['available']}")
