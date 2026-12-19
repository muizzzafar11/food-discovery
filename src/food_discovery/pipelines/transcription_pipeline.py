"""Extract native captions from saved metadata into independent source artifacts."""

import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

from food_discovery.collectors.subtitle_http import fetch_subtitle, safe_subtitle_url
from food_discovery.core.api_usage import exclusive_lock, write_json_atomic
from food_discovery.preprocessing.subtitles import SubtitleError, parse_subtitles

SOURCES = ("youtube", "instagram", "tiktok")
EXPECTED = {"no_subtitle_metadata", "no_usable_track", "invalid_url"}
HUMAN = {"original", "human", "manual", "creator", "uploader", "user", "human-provided", "creator-provided"}
AUTOMATIC = {"asr", "auto", "automatic", "auto-generated", "automatic speech recognition"}


def subtitle_metadata(source, row):
    # The current YouTube metadata contains only a caption-availability flag.
    # Instagram's post caption and optional generated transcript are different evidence.
    if source != "tiktok":
        return None
    raw = row.get("raw")
    video = raw.get("videoMeta") if isinstance(raw, dict) else None
    return video.get("subtitleLinks") if isinstance(video, dict) else None


def track_field(value):
    if isinstance(value, str) and re.fullmatch(r"[\w .:-]{1,80}", value) and value.strip():
        return value
    return None


def track_priority(track):
    language = (track["language"] or "").casefold()
    primary = re.split(r"[-_]", language, maxsplit=1)[0]
    languages = ({"en", "eng", "english"}, {"fr", "fra", "fre", "french", "français"})
    preference = next((index for index, group in enumerate(languages) if primary in group), len(languages))
    labels = {(track[field] or "").casefold().strip() for field in ("subtitle_source", "subtitle_source_label")}
    origin = 2 if labels & AUTOMATIC else 0 if labels & HUMAN else 1
    return preference, origin


def select_track(metadata):
    if metadata is None or metadata == []:
        return None, "no_subtitle_metadata"
    if not isinstance(metadata, list):
        return None, "no_usable_track"
    candidates = []
    unsafe_link = False
    for entry in metadata:
        if not isinstance(entry, dict):
            continue
        links = [entry.get(key) for key in ("downloadLink", "tiktokLink")]
        url = next((value for value in links if safe_subtitle_url(value)), None)
        if url is None:
            unsafe_link |= any(isinstance(value, str) and bool(value) for value in links)
            continue
        candidates.append(dict(url=url, language=track_field(entry.get("language")),
                               subtitle_source=track_field(entry.get("source")),
                               subtitle_source_label=track_field(entry.get("sourceUnabbreviated")),
                               subtitle_version=track_field(entry.get("version"))))
    if not candidates:
        return None, "invalid_url" if unsafe_link else "no_usable_track"
    return min(candidates, key=track_priority), None


def read_artifact(path, source, collection="videos", *, optional=False, raw=False):
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if optional:
            return {}
        raise ValueError(f"Missing raw artifact for {source}: {path}") from None
    except (OSError, ValueError, RecursionError):
        raise ValueError(f"Could not read local artifact {path}") from None
    if (not isinstance(artifact, dict) or artifact.get("source", source) != source
            or not isinstance(artifact.get(collection), list)):
        raise ValueError(f"Invalid artifact structure in {path}")
    rows = {}
    key = "id" if raw and source == "youtube" else "source_id"
    for row in artifact[collection]:
        identifier = row.get(key) if isinstance(row, dict) else None
        if (not isinstance(identifier, str) or not identifier.strip() or not identifier.isprintable()
                or row.get("source", source) != source):
            raise ValueError(f"Invalid source identity in {path}")
        if not raw and identifier in rows:
            raise ValueError(f"Duplicate source identity in {path}")
        rows.setdefault(identifier, row)
    return rows


def transcribe(source, *, source_ids=None, limit=None, force=False, dry_run=False, data_dir=Path("data"), method="native", media=None):
    if source not in SOURCES:
        raise ValueError("Unsupported transcription source")
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise ValueError("--limit must be a positive integer")
    if method not in ("native","auto","whisper") or media and (method == "native" or len(source_ids or []) != 1):
        raise ValueError("Local media requires one source ID and method whisper or auto")
    options = dict(method=method, media=media, directory=data_dir / "media" / source)
    records = read_artifact(data_dir / "raw" / f"{source}.json", source, raw=True)
    requested = set(source_ids) if source_ids is not None else records.keys()
    if requested - records.keys():
        raise ValueError(f"{len(requested - records.keys())} requested source IDs are absent from the {source} raw artifact")
    output = data_dir / "transcripts" / f"{source}.json"
    failures = data_dir / "failed/transcription" / f"{source}.json"
    if dry_run:
        return run_transcription(source, records, requested, limit, force, output, failures, dry_run=True, **options)
    with exclusive_lock(output):
        return run_transcription(source, records, requested, limit, force, output, failures, dry_run=False, **options)


def run_transcription(source, records, requested, limit, force, output, failure_path, *, dry_run, method, media, directory):
    from food_discovery.preprocessing.local_whisper import local_media, settings, transcribe_files
    stored = read_artifact(output, source, optional=True)
    if any(not isinstance(row.get("transcript"), str) or not row["transcript"].strip() for row in stored.values()):
        raise ValueError(f"Invalid successful transcript in {output}")
    before = len(stored.keys() & records.keys())
    diagnostics = read_artifact(failure_path, source, "failures", optional=True)
    original_diagnostics = diagnostics.copy()
    config = settings()
    counts = Counter()
    unavailable = Counter()
    pending = []
    for source_id, row in records.items():
        metadata = subtitle_metadata(source, row)
        counts["metadata"] += metadata is not None and metadata != []
        if source_id not in requested:
            continue
        track, issue = select_track(metadata)
        prior_method = stored.get(source_id, {}).get("method")
        upgrade_native = prior_method == "whisper" and method != "whisper" and track is not None
        keep_native = prior_method == "native_subtitles" and method == "whisper"
        if source_id in stored and (keep_native or not force and not upgrade_native):
            counts["skipped"] += 1
            retrieved = stored[source_id].get("retrieved_at")
            attempted = diagnostics.get(source_id, {}).get("attempted_at")
            if not dry_run and isinstance(retrieved, str) and isinstance(attempted, str) and retrieved > attempted:
                diagnostics.pop(source_id)
            continue
        if method == "whisper":
            pending.append((source_id, None))
            continue
        if issue and method == "auto" and config["enabled"]:
            pending.append((source_id, None))
        elif issue:
            unavailable[issue] += 1
            if not dry_run:
                record_failure(diagnostics, source_id, issue, source_id in stored)
        else:
            pending.append((source_id, track))
    queue = pending[:limit]
    if not dry_run:
        native = [(key, track) for key, track in queue if track]
        failures = retrieve_queue(native, stored, diagnostics, counts)
        if counts["success"]:
            save_artifact(output, source, "videos", stored)
        files = {}
        for key, track in queue:
            if track and (method != "auto" or key in stored or key not in diagnostics or not config["enabled"]):
                continue
            if not config["enabled"]:
                failures["whisper_disabled"] += 1
                record_failure(diagnostics, key, "whisper_disabled", key in stored)
                continue
            path = local_media(directory, key, media)
            if path is None:
                unavailable["pending_local_media"] += 1
                record_failure(diagnostics, key, "pending_local_media", key in stored)
                if method == "whisper":
                    failures["missing_requested_media"] += 1
                continue
            if key in stored and stored[key]["method"] == "native_subtitles":
                continue
            files[key] = path
        for key, transcript, error in transcribe_files(files, config):
            if error:
                failures[error] += 1
                record_failure(diagnostics, key, error, key in stored)
            else:
                stored[key] = transcript
                diagnostics.pop(key, None)
                counts["success"] += 1
                save_artifact(output, source, "videos", stored)
        if diagnostics != original_diagnostics:
            save_artifact(failure_path, source, "failures", diagnostics)
    else:
        failures = Counter()

    print(f"Source: {source}")
    print(f"Total videos: {len(records)} | Previously transcribed: {before} | Selected by source ID: {len(requested)}")
    print(f"Videos with subtitle metadata: {counts['metadata']} | Without: {len(records) - counts['metadata']}")
    print(f"Eligible pending videos: {len(pending)} | Selected after limit: {len(queue)} | Skipped existing: {counts['skipped']}")
    for reason, count in sorted((unavailable + failures).items()):
        print(f"  {reason}: {count}")
    if dry_run:
        unique = len({track["url"] for _, track in queue if track})
        print(f"Local Whisper candidates: {sum(track is None for _, track in queue)}")
        print(f"Dry run: {unique} unique subtitle URLs planned. No subtitle access or response format has been verified.")
    else:
        print(f"Attempted retrievals (unique URLs): {counts['attempted']} | Retrieved subtitle payloads: {counts['retrieved']} "
              f"| Parsed unique tracks: {counts['parsed']} | Successful video transcripts: {counts['success']} "
              f"| Reused URL results: {counts['reused']}")
        if counts["deferred"]:
            print(f"Deferred after rate limiting: {counts['deferred']}")
    current = [stored[source_id] for source_id in records.keys() & stored.keys()]
    words = sum(len(row["transcript"].split()) for row in current)
    coverage = len(current) / len(records) if records else 0
    print(f"Total stored transcripts: {len(stored)} | Transcript coverage: {coverage:.1%} "
          f"({len(current)}/{len(records)}) | Words in current dataset: {words}")
    if current:
        print(f"Average transcript length: {words / len(current):.1f} words")
    print(f"Output: {output}")
    if diagnostics:
        print(f"Diagnostics: {failure_path}")
    return int(bool(failures))


def retrieve_queue(queue, stored, diagnostics, counts):
    failures = Counter()
    cache = {}
    if not queue:
        return failures
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        for index, (source_id, track) in enumerate(queue):
            url = track["url"]
            if url in cache:
                counts["reused"] += 1
            else:
                counts["attempted"] += 1
                try:
                    payload = fetch_subtitle(client, url)
                    counts["retrieved"] += 1
                    cache[url] = parse_subtitles(payload)
                    counts["parsed"] += 1
                except SubtitleError as exc:
                    cache[url] = str(exc)
            result = cache[url]
            if isinstance(result, str):
                failures[result] += 1
                record_failure(diagnostics, source_id, result, source_id in stored)
                if result == "rate_limited":
                    counts["deferred"] = len(queue) - index - 1
                    break
                continue
            metadata = {key: value for key, value in track.items() if key != "url"}
            from hashlib import sha256
            stored[source_id] = dict(source_id=source_id, method="native_subtitles",
                                     transcript_hash=sha256(result["transcript"].encode()).hexdigest(), **metadata,
                                     **result, retrieved_at=datetime.now(UTC).isoformat())
            diagnostics.pop(source_id, None)
            counts["success"] += 1
    return failures


def auto_native(source, ids):
    import os
    if source != "tiktok" or os.getenv("AUTO_NATIVE_SUBTITLES", "").lower() != "true":
        return
    try:
        if ids:
            status = transcribe(source, source_ids=ids)
            print("Post-collection subtitles:", "partial failure" if status else "complete")
    except (ValueError, OSError) as exc:
        print(f"Post-collection subtitles failed: {exc}")


def record_failure(diagnostics, source_id, reason, retained_previous):
    status = "unavailable" if reason in EXPECTED else "failed"
    fields = dict(source_id=source_id, status=status, reason=reason, retained_previous=retained_previous)
    previous = diagnostics.get(source_id, {})
    if status == "failed" or any(previous.get(key) != value for key, value in fields.items()):
        diagnostics[source_id] = dict(fields, attempted_at=datetime.now(UTC).isoformat())


def save_artifact(path, source, collection, rows):
    write_json_atomic(path, dict(source=source, updated_at=datetime.now(UTC).isoformat(),
                                 **{collection: list(rows.values())}))
