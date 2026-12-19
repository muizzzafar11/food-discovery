"""Build and fingerprint the exact food evidence used in extraction."""

import hashlib
import json
import re
from collections import Counter
from urllib.parse import parse_qsl, urlsplit

from food_discovery.extraction.ai_extractor import ExtractionError, extraction_prompt

MAX_PROMPT_BYTES = 24_000
DIGEST = re.compile(r"[0-9a-f]{64}")
SOURCE_URL = re.compile(r"""https?://[^\s<>"'\]]+""", re.IGNORECASE)
DOWNLOAD_EXTENSIONS = (".mp4", ".mp3", ".m4a", ".wav", ".webm", ".m3u8", ".srt", ".vtt")
SIGNED_QUERY_KEYS = {"expires", "signature", "sig", "token", "policy", "key-pair-id", "auth", "hdnea"}


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_evidence(text):
    """Omit obvious signed or media download URLs embedded in source text."""
    def substitute(match):
        url = match[0]
        try:
            parts = urlsplit(url)
            private = any(
                name in SIGNED_QUERY_KEYS or "token" in name or "signature" in name
                or name.startswith(("x-amz-", "x-goog-")) or name == "x-expires"
                for key, _ in parse_qsl(parts.query) if (name := key.casefold())
            )
            if private or parts.username or parts.password or parts.path.lower().endswith(DOWNLOAD_EXTENSIONS):
                return ""
        except ValueError:
            return ""
        return url

    if text is None:
        return None
    if not isinstance(text, str):
        raise ExtractionError("Extraction evidence must be text or null.")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise ExtractionError("Invalid text encoding in extraction evidence.") from None
    return SOURCE_URL.sub(substitute, text)


def transcript_inputs(rows):
    transcripts = {}
    for source_id, row in rows.items():
        text = clean_evidence(row.get("transcript"))
        if not text or not text.strip():
            raise ExtractionError(f"Empty or unusable transcript for source ID {source_id}.")
        method, language = row.get("method"), row.get("language")
        if any(value is not None and (not isinstance(value, str) or not re.fullmatch(r"[\w .:-]{1,80}", value))
               for value in (method, language)):
            raise ExtractionError(f"Invalid transcript method or language for source ID {source_id}.")
        transcripts[source_id] = dict(text=text.strip(), method=method, language=language)
    return transcripts


def prior_provenance(artifact, stored):
    info = artifact.get("provenance", {})
    if not isinstance(info, dict) or info.keys() - stored.keys():
        raise ExtractionError("Invalid extraction provenance in the stored artifact.")
    for row in info.values():
        if (not isinstance(row, dict) or not valid_hash(row.get("input_hash"))
                or type(row.get("transcript_used")) is not bool
                or (row["transcript_used"] and not valid_hash(row.get("transcript_hash")))
                or (not row["transcript_used"] and row.get("transcript_hash") is not None)
                or type(row.get("first_extraction_used_transcript", row["transcript_used"])) is not bool):
            raise ExtractionError("Invalid extraction provenance in the stored artifact.")
    return info


def valid_hash(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def first_used_transcript(prior):
    return prior.get("first_extraction_used_transcript", prior.get("transcript_used", False))


def plan_inputs(source, processed, stored, provenance, transcripts, *, source_ids, force):
    selected = set(source_ids) if source_ids is not None else None
    videos, fingerprint, stats = [], {}, Counter()
    if selected is not None:
        stats["absent"] = len(selected - processed.keys())
    for source_id, row in processed.items():
        if selected is not None and source_id not in selected:
            continue
        try:
            eligible = row["relevance"]["status"] in ("relevant", "uncertain")
            if not eligible:
                stats["irrelevant"] += 1
                continue
            video = dict(source_id=source_id, title=clean_evidence(row["title"]),
                         description=clean_evidence(row["description"]))
        except (KeyError, TypeError):
            raise ExtractionError(f"Invalid processed metadata for source ID {source_id}.") from None
        transcript = transcripts.get(source_id)
        prior = provenance.get(source_id, {})
        used = transcript is not None
        prior_used = prior.get("transcript_used", False)
        if used:
            video["transcript"] = transcript["text"]
        input_hash = sha256(json.dumps({"source": source, **video}, ensure_ascii=False,
                                      sort_keys=True, separators=(",", ":")))
        if used:
            # Keep the spoken evidence once when a written field repeats it verbatim.
            for key in ("title", "description"):
                if video[key] is not None and video[key].strip() == video["transcript"]:
                    video[key] = None
        if source_id not in stored:
            reason = "new"
        elif prior_used and not used:
            reason = "missing"
        elif used and not prior_used:
            reason = "new_transcripts"
        elif prior and prior["input_hash"] != input_hash:
            reason = "changed"
        else:
            reason = "unchanged"
        stats[reason] += 1
        if reason == "missing" and not force:
            continue
        if reason == "unchanged" and not (force or selected is not None):
            continue
        if reason == "missing":
            stats["downgrades"] += 1
        videos.append(video)
        fingerprint[source_id] = dict(
            input_hash=input_hash, transcript_hash=sha256(transcript["text"]) if used else None,
            transcript_used=used, transcript_method=transcript["method"] if used else None,
            transcript_language=transcript["language"] if used else None,
            first_extraction_used_transcript=first_used_transcript(prior) if source_id in stored else used,
        )
    return videos, fingerprint, stats


def plan_batches(videos, batch_size):
    """Measure bytes of the prompt sent to Codex, including instructions and JSON escaping."""
    batches, current, oversized = [], [], []
    for index, video in enumerate(videos):
        if len(extraction_prompt([video]).encode("utf-8")) > MAX_PROMPT_BYTES:
            oversized.append((index, video))
            continue
        if current and (len(current) == batch_size
                        or len(extraction_prompt([*current, video]).encode("utf-8")) > MAX_PROMPT_BYTES):
            batches.append(current)
            current = []
        current.append(video)
    if current:
        batches.append(current)
    return batches, oversized
