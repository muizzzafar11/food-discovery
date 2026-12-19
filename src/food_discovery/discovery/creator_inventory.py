"""Offline evidence and manual configuration for public creator profiles."""

import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from food_discovery.core.api_usage import write_json_atomic
from food_discovery.database.import_artifacts import group_rows, resolution_mentions

SOURCES = ("instagram", "tiktok", "youtube")
CREATOR_FILE = "master_creator_inventory.json"
TYPES = ("food_influencer", "restaurant", "home_seller", "food_media",
         "lifestyle_creator", "individual", "unknown")
EMPTY = {"creators": [], "rejected_matches": []}
PROFILE_HOSTS = {
    "instagram": ("instagram.com", "www.instagram.com"),
    "tiktok": ("tiktok.com", "www.tiktok.com"),
    "youtube": ("youtube.com", "www.youtube.com"),
}


def stable_id(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        return value if not value.isdecimal() or value.strip("0") else None
    return None


def handle(value, source):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if "://" in value:
        try:
            url = urlsplit(value)
            if url.scheme != "https" or url.netloc.lower() not in PROFILE_HOSTS[source]:
                return None
            value = url.path.strip("/")
            if source != "instagram" and not value.startswith("@"):
                return None
            if source == "instagram" and value.lower() in {
                "p", "reel", "reels", "stories", "explore", "accounts", "direct", "tv",
            }:
                return None
        except ValueError:
            return None
    value = value.removeprefix("@")
    return value.lower() if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value) else None


def profile_key(row):
    return row["source"], row["author_id"]


def check_reference(row, sources):
    if not isinstance(row, dict) or not isinstance(row.get("source"), str) or row["source"] not in sources:
        raise ValueError("Invalid creator profile source")
    if not isinstance(row.get("author_id"), str) or not stable_id(row["author_id"]):
        raise ValueError("A stable string creator author_id is required")
    return profile_key(row)


def validate_manual(manual, sources=SOURCES):
    if (not isinstance(manual, dict) or set(manual) != set(EMPTY)
            or any(not isinstance(manual[key], list) for key in EMPTY)):
        raise ValueError("Creator inventory requires creators and rejected_matches arrays")
    ids, assignments, rejected = set(), {}, set()
    for creator in manual["creators"]:
        if not isinstance(creator, dict) or not isinstance(creator.get("id"), str) or not stable_id(creator["id"]):
            raise ValueError("A stable internal creator id is required")
        creator_id = creator["id"]
        if creator_id in ids:
            raise ValueError("Duplicate internal creator id")
        ids.add(creator_id)
        if not isinstance(creator.get("display_name"), str) or not creator["display_name"].strip():
            raise ValueError("A preferred creator display_name is required")
        if creator.get("classification") not in (None, *TYPES):
            raise ValueError("Invalid creator classification")
        if not isinstance(creator.get("profiles"), list) or not creator["profiles"]:
            raise ValueError("A creator requires at least one verified profile")
        for profile in creator["profiles"]:
            key = check_reference(profile, sources)
            if key in assignments:
                raise ValueError("Duplicate or conflicting platform profile assignment")
            assignments[key] = creator_id
            if "username" in profile and not handle(profile["username"], key[0]):
                raise ValueError("Invalid creator profile username")
            for option in ("monitoring_enabled", "excluded"):
                if type(profile.get(option, False)) is not bool:
                    raise ValueError(f"Invalid creator {option} setting")
    for decision in manual["rejected_matches"]:
        if not isinstance(decision, dict) or not isinstance(decision.get("profiles"), list) or len(decision["profiles"]) != 2:
            raise ValueError("A rejected creator match requires two profiles")
        left, right = pair = tuple(sorted(check_reference(row, sources) for row in decision["profiles"]))
        if left[0] == right[0] or pair in rejected or (
            left in assignments and assignments[left] == assignments.get(right)
        ):
            raise ValueError("Duplicate or conflicting rejected creator association")
        rejected.add(pair)
    return manual


def read_optional(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def load_manual():
    from food_discovery.discovery.inventory_loader import load_inventories

    inventories = load_inventories()
    sources = {row["id"] for row in inventories["master_source_inventory.json"]["sources"]}
    return validate_manual(inventories[CREATOR_FILE], sources.intersection(SOURCES))


def profile_metadata(source, row):
    raw = row.get("raw") or {}
    if source == "youtube":
        snippet = row.get("snippet") or {}
        return row.get("source_id", row.get("id")), stable_id(row.get("author_id") or snippet.get("channelId")), None, (
            row.get("author") or snippet.get("channelTitle")
        ), row.get("published_at") or snippet.get("publishedAt")
    owner = raw.get("authorMeta") or {}
    author_id = row.get("author_id") or (raw.get("ownerId") if source == "instagram" else owner.get("id"))
    name = raw.get("ownerFullName") if source == "instagram" else owner.get("nickName")
    username = (raw.get("ownerUsername") if source == "instagram" else owner.get("name")) or row.get("author")
    return row.get("source_id"), stable_id(author_id), handle(username, source), name, row.get("published_at")


ENGAGEMENT_FIELDS = {
    "instagram": {"likes": "likesCount", "comments": "commentsCount", "plays": "videoPlayCount", "shares": "sharesCount"},
    "tiktok": {"likes": "diggCount", "comments": "commentCount", "plays": "playCount", "shares": "shareCount"},
    "youtube": {"likes": "likeCount", "comments": "commentCount", "views": "viewCount"},
}


def engagement_values(source, row):
    payload = (row.get("statistics") if source == "youtube" else row.get("raw")) or {}
    values = {}
    for metric, key in ENGAGEMENT_FIELDS[source].items():
        standardized = metric.removesuffix("s") + "_count"
        value = row.get(standardized)
        if value is None:
            value = payload.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,30}", value):
            value = int(value)
        if type(value) is int and value >= 0:
            values[metric] = value
    return values


def caption(row):
    snippet = row.get("snippet") or {}
    return " ".join(value for key in ("title", "description")
                    if isinstance(value := row.get(key) or snippet.get(key), str))


def publication(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return parsed.astimezone(UTC).isoformat()
        except ValueError:
            pass
    return None


def evidence_rows(data_dir, stage, source):
    return read_optional(data_dir / stage / f"{source}.json", {}).get("videos", [])


def discover(data_dir=Path("data"), *, manual=None):
    from food_discovery.classification.creator_classifier import classify_creator

    manual = load_manual() if manual is None else validate_manual(manual)
    configured = {profile_key(profile): (creator, profile) for creator in manual["creators"]
                  for profile in creator["profiles"]}
    content, mapped, extracted = defaultdict(list), {}, {}
    for source in SOURCES:
        for stage in ("processed", "raw"):
            for row in evidence_rows(data_dir, stage, source):
                source_id, *metadata = profile_metadata(source, row)
                if isinstance(source_id, str) and source_id:
                    content[source, source_id].append((*metadata, caption(row), engagement_values(source, row)))
        for stage, index in (("mapped", mapped), ("extracted", extracted)):
            for row in evidence_rows(data_dir, stage, source):
                index[source, row["source_id"]] = row

    resolution = read_optional(data_dir / "resolved/sellers.json", None)
    assignments = resolution_mentions(resolution, group_rows(resolution), mapped)[0] if resolution else {}
    unresolved, profiles = [], defaultdict(list)
    for key, rows in sorted(content.items()):
        ids = {row[0] for row in rows if row[0]}
        if len(ids) == 1:
            profiles[key[0], ids.pop()].append((key, rows))
        else:
            unresolved.append(dict(source=key[0], source_id=key[1],
                                   reason="conflicting_author_ids" if ids else "missing_author_id"))
    result = []
    for key, records in sorted(profiles.items()):
        creator, settings = configured.get(key, ({}, {}))
        usernames, names, dates, reviews = set(), set(), set(), []
        foods, locations, sellers = set(), set(), set()
        public_text = []
        review_sellers = {}
        engagement = defaultdict(list)
        mention_count = unresolved_count = unassessed_count = 0
        for content_key, rows in records:
            text_variations = set()
            observed_metrics = {}
            for author_id, username, name, published, text, metrics in rows:
                if author_id != key[1]:
                    continue
                for metric, value in metrics.items():
                    observed_metrics.setdefault(metric, value)
                if text:
                    text_variations.add(text)
                if username:
                    usernames.add(username)
                if isinstance(name, str) and name.strip():
                    names.add(name.strip())
                if instant := publication(published):
                    dates.add(instant)
            for metric, value in observed_metrics.items():
                engagement[metric].append(value)
            if text_variations:
                public_text.append(max(text_variations, key=lambda text: (len(text), text)))
            review = mapped.get(content_key, extracted.get(content_key))
            if review is None:
                continue
            reviews.append(review)
            foods.update(food["food_id"] for food in review.get("mapped_unassigned_food_items", []) if food.get("food_id"))
            for index, mention in enumerate(review["sellers"]):
                mention_count += 1
                ref = content_key, index
                if ref not in assignments:
                    unassessed_count += 1
                elif assignments[ref] is None:
                    unresolved_count += 1
                else:
                    sellers.add(assignments[ref])
                    review_sellers[len(reviews) - 1, index] = assignments[ref]
                foods.update(food["food_id"] for food in mention.get("mapped_food_items", []) if food.get("food_id"))
                if location := (mention.get("mapped_location") or {}).get("location_id"):
                    locations.add(location)
        source, author_id = key
        username = handle(settings.get("username"), source) or (next(iter(usernames)) if len(usernames) == 1 else None)
        profile_url = f"https://www.youtube.com/channel/{author_id}" if source == "youtube" and re.fullmatch(
            r"UC[A-Za-z0-9_-]{22}", author_id
        ) else None
        if source != "youtube" and username:
            prefix = "@" if source == "tiktok" else ""
            profile_url = f"https://www.{source}.com/{prefix}{username}/"
        suggested, evidence, reviewed_count = classify_creator(reviews, names, public_text, review_sellers)
        confirmed = creator.get("classification")
        result.append(dict(
            source=source, author_id=author_id, username=username, observed_usernames=sorted(usernames),
            display_names=sorted(names), profile_url=profile_url, content_count=len(records),
            analyzed_content_count=len(reviews), reviewed_content_count=reviewed_count,
            seller_mention_count=mention_count, resolved_seller_count=len(sellers),
            unresolved_seller_mention_count=unresolved_count, unassessed_seller_mention_count=unassessed_count,
            food_ids=sorted(foods), location_ids=sorted(locations),
            engagement={metric: dict(reported_content_count=len(engagement[metric]),
                                     total=sum(engagement[metric]) if engagement[metric] else None)
                        for metric in sorted(ENGAGEMENT_FIELDS[source])},
            earliest_published_at=min(dates, default=None), latest_published_at=max(dates, default=None),
            suggested_classification=suggested, classification_evidence=evidence,
            confirmed_classification=confirmed, effective_classification=confirmed or suggested,
            monitoring_enabled=settings.get("monitoring_enabled", False) and not settings.get("excluded", False),
            excluded=settings.get("excluded", False),
        ))
    artifact = dict(content_count=len(content), profiles=result, unresolved_content=unresolved)
    write_json_atomic(data_dir / "creators/discovered.json", artifact)
    return artifact
