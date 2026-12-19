"""Atomic merge of standardized social metadata and original permitted evidence."""

import json
import re
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from food_discovery.core.api_usage import exclusive_lock, write_json_atomic

PRIVATE_FIELDS = {
    "authorization", "headers", "cookie", "cookies", "sessioncookie", "sessioncookies",
    "sessionid", "password", "token", "apitoken", "apifyapitoken", "accesstoken",
    "refreshtoken", "credentials", "requestheaders", "responseheaders", "proxycredentials",
    "proxypassword", "setcookie", "apikey", "mstoken", "xsignature", "xbogus", "xgnarly",
}


def string_id(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value) and value.strip("0"):
        return value
    return None


def optional_text(value):
    return value if isinstance(value, str) else None


def field_key(value):
    return re.sub(r"[^a-z]", "", value.lower())


def permitted_metadata(value, omit=()):
    if isinstance(value, list):
        return [permitted_metadata(item, omit) for item in value]
    if isinstance(value, dict):
        return {key: permitted_metadata(item, omit) for key, item in value.items()
                if field_key(key) not in PRIVATE_FIELDS and key not in omit}
    if isinstance(value, str) and value.startswith(("https://", "http://")):
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.username is not None or url.password is not None:
            return None
        if any(field_key(key) in PRIVATE_FIELDS or "token" in key.lower()
               for key, _ in parse_qsl(url.query)):
            return urlunsplit(url._replace(query="", fragment=""))
    return value


def merge_records(path, source, records, standardize, identity, provenance, *, omit=()):
    collected = datetime.now(UTC).isoformat()
    counts = dict(valid=0, new=0, existing=0, duplicates=0, invalid=0)
    creator_id = provenance.get("author_id")
    with exclusive_lock(path):
        artifact = {"source": source, "videos": []}
        if path.exists():
            artifact = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(artifact, dict) or artifact.get("source") != source
                or not isinstance(artifact.get("videos"), list)):
            raise ValueError(f"Invalid {source} raw artifact")
        videos = artifact["videos"]
        stored = {}
        changed = False
        for row in videos:
            if (not isinstance(row, dict) or row.get("source") != source
                    or not isinstance(row.get("source_id"), str) or not row["source_id"]):
                raise ValueError(f"Invalid existing {source} record identity")
            stored.update((key, row) for key in identity(row))
        seen = set()
        for record in records:
            permitted = permitted_metadata(record, omit)
            content = standardize(permitted)
            if content is None:
                counts["invalid"] += 1
                continue
            counts["valid"] += 1
            content["raw"] = permitted
            keys = identity(content)
            if keys & seen:
                counts["duplicates"] += 1
            elif keys & stored.keys():
                counts["existing"] += 1
                if creator_id:
                    for key in keys & stored.keys():
                        existing = stored[key]
                        if existing.get("author_id") not in (None, creator_id):
                            raise ValueError(f"Existing {source} content belongs to a different creator ID")
                        if existing.get("author_id") is None:
                            existing["author_id"] = creator_id
                            changed = True
                        if ((existing.get("collection") or {}).get("method") != "creator"
                                and "creator_collection" not in existing):
                            existing["creator_collection"] = dict(provenance, collected_at=collected)
                            changed = True
            else:
                content["collection"] = dict(provenance, collected_at=collected)
                videos.append(content)
                counts["new"] += 1
            seen.update(keys)
        if counts["new"] or changed:
            artifact["collected_at"] = collected
            write_json_atomic(path, artifact)
        return dict(counts, total=len(videos))
