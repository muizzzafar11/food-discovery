import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from food_discovery.core.api_usage import exclusive_lock, unique_keys, write_json_atomic
from food_discovery.extraction.ai_extractor import (
    EXTRACTION_INSTRUCTIONS,
    SCHEMA_PATH,
    USAGE_LABELS,
    ExtractionError,
    ExtractionResponseError,
    codex_command,
    extract_food_data,
    extraction_settings,
    print_extraction_settings,
    serialize_videos,
)
from food_discovery.extraction.inputs import (
    MAX_PROMPT_BYTES, first_used_transcript, plan_batches, plan_inputs, prior_provenance, transcript_inputs,
)
from food_discovery.validation.extraction_validator import BatchIntegrityError, validate_extraction


def read_records(path, source, *, collection="videos", optional=False, require_source=False):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except FileNotFoundError:
        if optional:
            return {}, {}
        raise ExtractionError(f"Missing {source} extraction input: {path}") from None
    except (OSError, ValueError, RecursionError):
        raise ExtractionError(f"Could not read the {source} artifact at {path}") from None
    if (not isinstance(payload, dict) or payload.get("source", None if require_source else source) != source
            or not isinstance(payload.get(collection), list)):
        raise ExtractionError(f"Invalid structure or source platform in {path}")
    records = {}
    for record in payload[collection]:
        source_id = record.get("source_id") if isinstance(record, dict) else None
        if (not isinstance(source_id, str) or not source_id.strip() or not source_id.isprintable()
                or source_id in records or record.get("source", source) != source):
            raise ExtractionError(f"Invalid or duplicate source identity in {path}")
        records[source_id] = record
    return payload, records


def run_extraction_pipeline(source, force=False, source_ids=None, batch_size=20, *, dry_run=False, upgrade_schema=False):
    if type(batch_size) is not int or batch_size <= 0:
        raise ExtractionError("Batch size must be a positive integer")

    failure_path = Path(f"data/failed/extraction/{source}.json")
    if dry_run:
        return extract_source(source, force, source_ids, batch_size, failure_path, dry_run=True, upgrade_schema=upgrade_schema)
    # Serialize runs for this source so condition checks and atomic saves use a consistent history.
    try:
        with exclusive_lock(failure_path):
            return extract_source(source, force, source_ids, batch_size, failure_path, upgrade_schema=upgrade_schema)
    except OSError:
        raise ExtractionError(f"Could not save or lock local extraction files for {source}.") from None


def archive_baselines(source, stored, provenance):
    path = Path(f"data/baselines/extraction/{source}.json")
    artifact, baselines = read_records(path, source, optional=True, require_source=True)
    archived = prior_provenance(artifact, baselines)
    additions = {
        source_id: row for source_id, row in stored.items()
        if source_id not in baselines
        and not provenance.get(source_id, {}).get("transcript_used")
        and not first_used_transcript(provenance.get(source_id, {}))
    }
    if additions:
        baselines.update(additions)
        archived.update({source_id: provenance[source_id] for source_id in additions if source_id in provenance})
        try:
            write_json_atomic(path, dict(source=source, updated_at=datetime.now(UTC).isoformat(),
                                         videos=list(baselines.values()), provenance=archived))
        except OSError:
            raise ExtractionError(f"Could not preserve caption-only baselines at {path}. "
                                  "The affected extraction batch was not sent.") from None
        print(f"Preserved {len(additions)} caption-only baselines at {path}")


def print_plan(source, processed, stored, transcripts, videos, stats, batches, oversized, batch_size):
    print(f"Source: {source}")
    print(f"Processed videos: {len(processed)}")
    print(f"Previously extracted: {len(stored)}")
    print(f"Available transcripts: {len(transcripts.keys() & processed.keys())}")
    print(f"Unmatched transcript records ignored: {len(transcripts.keys() - processed.keys())}")
    print(f"New videos: {stats['new']}")
    print(f"Newly available transcripts: {stats['new_transcripts']}")
    print(f"Changed extraction inputs: {stats['changed']}")
    print(f"Unchanged videos: {stats['unchanged']}")
    print(f"Previously enhanced but missing transcript: {stats['missing']}")
    if stats["missing"] > stats["downgrades"]:
        print(f"Preserving {stats['missing'] - stats['downgrades']} enhanced extractions until transcripts return.")
    if stats["downgrades"]:
        print(f"Forced refresh will use less evidence for {stats['downgrades']} videos.")
    if stats["absent"] or stats["irrelevant"]:
        print(f"Selection exclusions: {stats['absent']} IDs absent from processed data, "
              f"{stats['irrelevant']} videos excluded by relevance")
    planned = [video for batch in batches for video in batch]
    enhanced = sum("transcript" in video for video in planned)
    words = sum(len(video.get("transcript", "").split()) for video in planned)
    print(f"Videos requiring extraction: {len(videos)}")
    print(f"Transcript-enhanced inputs: {enhanced} | Caption-only inputs: {len(planned) - enhanced}")
    print(f"Total transcript words: {words}")
    print(f"Planned batches: {len(batches)} | Maximum videos per batch: {batch_size} | "
          f"Prompt limit: {MAX_PROMPT_BYTES:,} UTF-8 bytes")
    if batches:
        print("Planned batch sizes: " + ", ".join(str(len(batch)) for batch in batches))
    for _, video in oversized:
        print(f"Oversized input, will not be sent: {video['source_id']}")


def extract_source(source, force, source_ids, batch_size, failure_path, *, dry_run=False, upgrade_schema=False):
    input_path = Path(f"data/processed/{source}.json")
    output_path = Path(f"data/extracted/{source}.json")
    transcript_path = Path(f"data/transcripts/{source}.json")
    warning_path = Path(f"data/warnings/extraction/{source}.json")
    _, processed = read_records(input_path, source)
    stored_artifact, stored = read_records(output_path, source, optional=True)
    _, prior_failures = read_records(failure_path, source, collection="failures", optional=True)
    _, transcript_rows = read_records(transcript_path, source, optional=True, require_source=True)
    transcripts = transcript_inputs(transcript_rows)
    provenance = prior_provenance(stored_artifact, stored)
    legacy = {key for key, row in stored.items() if row.get("schema_version", 1) == 1}
    print(f"Pending schema upgrades: {len(legacy)}")
    if upgrade_schema:
        source_ids = legacy if source_ids is None else legacy.intersection(source_ids)
    videos, fingerprint, stats = plan_inputs(source, processed, stored, provenance, transcripts,
                                            source_ids=source_ids, force=force)
    add_account_mentions(source, videos, processed, fingerprint)

    from food_discovery.ai.ollama_provider import extraction_provider, OllamaSettings, extract_ollama
    provider = extraction_provider()
    ollama = OllamaSettings.from_env() if provider == "ollama" else None
    if ollama:
        batch_size = 1
    batches, oversized = ([(video,) for video in videos], []) if ollama else plan_batches(videos, batch_size)
    initial_count = len(stored)
    print_plan(source, processed, stored, transcripts, videos, stats, batches, oversized, batch_size)
    model, effort = (ollama.model, None) if ollama else extraction_settings()
    if ollama:
        print(f"AI extraction provider: Ollama ({model})")
    else:
        print_extraction_settings(model, effort)
    if dry_run:
        if ollama:
            from food_discovery.ai.ollama_provider import request_payload
            for i, batch in enumerate(batches, 1):
                try:
                    size = request_payload(batch, ollama, context_limit=ollama.max_context)["options"]["num_ctx"]
                    print(f"Request {i}: {size:,} context tokens reserved")
                except ExtractionError as exc:
                    print(f"Request {i}: {exc}")
        else:
            print_prompt_sizes(batches)
        print("Dry run only. No extraction request or application artifact writes.")
        return
    if not videos:
        print("No videos to extract.")
        if any(failure.get("retained_previous") for failure in prior_failures.values()):
            print(f"Earlier refresh failures remain in {failure_path}. Retry those IDs with --source-ids.")
        return
    command = None if ollama else codex_command(model, effort)

    token_totals = Counter()
    usage_coverage = Counter()
    attempted = successful = validation_failures = request_failures = retained = batches_attempted = 0
    refreshed = attempted_transcripts = attempted_words = 0
    recovered_records = recovered_pairs = 0
    output = None
    fatal_reason = None
    if oversized:
        timestamp = datetime.now(UTC).isoformat()
        for index, video in oversized:
            source_id = video["source_id"]
            record = dict(source=source, source_id=source_id, batch_number=None, record_index=index,
                          requested_model=model, requested_reasoning_effort=effort, failed_at=timestamp,
                          retained_previous=source_id in stored, kind="input",
                          reason=f"Single video exceeds the {MAX_PROMPT_BYTES:,}-byte prompt limit")
            prior_failures[source_id] = record
            retained += record["retained_previous"]
            print_failure(record)
        write_json_atomic(failure_path, {"source": source, "failures": list(prior_failures.values())})
    for batch_number, batch in enumerate(batches, start=1):
        if any(video["source_id"] in stored and ("transcript" in video or upgrade_schema)
               and not provenance.get(video["source_id"], {}).get("transcript_used")
               and not first_used_transcript(provenance.get(video["source_id"], {}))
               for video in batch):
            archive_baselines(source, stored, provenance)
        legacy_batch = {v["source_id"] for v in batch} & legacy
        if legacy_batch:
            snapshot_path = Path(f"data/baselines/extraction/v1/{source}.json")
            snapshot, rows = read_records(snapshot_path, source, optional=True, require_source=True)
            saved_provenance = prior_provenance(snapshot, rows)
            additions = legacy_batch - rows.keys()
            if additions:
                rows.update({key: stored[key] for key in sorted(additions)})
                saved_provenance.update({key: provenance[key] for key in additions if key in provenance})
                write_json_atomic(snapshot_path, dict(source=source, videos=list(rows.values()), provenance=saved_provenance))
        print(f"\nProcessing batch {batch_number}/{len(batches)}")
        print(f"Videos in batch: {len(batch)}")
        attempted += len(batch)
        attempted_transcripts += sum("transcript" in video for video in batch)
        attempted_words += sum(len(video.get("transcript", "").split()) for video in batch)
        batches_attempted += 1
        usage = {}
        accepted = []
        recoveries = {}
        kind = "validation"
        try:
            if ollama:
                result, usage = extract_ollama(batch, ollama)
            else:
                result, usage = extract_food_data(batch, command=command)
            accepted, failures, recoveries = validate_extraction(batch, result, source, previous=stored)
            from food_discovery.extraction.observations import attribute_evidence
            for candidate in accepted.copy():
                key = candidate["source_id"]
                handle_issues = []
                try:
                    if (ollama or upgrade_schema or stored.get(key, {}).get("schema_version") == 2) and candidate.get("schema_version") != 2:
                        raise ValueError("Upgrade response lacks schema version 2")
                    from food_discovery.preprocessing.account_mentions import recover_handles
                    from food_discovery.validation.extraction_validator import validate_video
                    recover_handles(candidate,dict(processed[key],transcript=transcript_rows.get(key,{}).get("transcript")),stored.get(key,{}),handle_issues)
                    validate_video(candidate)
                    attribute_evidence(candidate, processed[key], transcript_rows.get(key, {}))
                    if handle_issues:
                        recoveries.setdefault(key,{"rating_issues":[]}).update(handle_issues=handle_issues,retained_previous=False)
                except ValueError as exc:
                    accepted.remove(candidate)
                    recoveries.pop(key, None)
                    failures[key] = {"record_index": next(i for i, v in enumerate(batch) if v["source_id"] == key),
                                     "reason": str(exc)}
                    if handle_issues:
                        failures[key].update(handle_issues=handle_issues,recovery_succeeded=False)
        except (BatchIntegrityError, ExtractionError) as exc:
            fatal_reason = str(exc)
            if isinstance(exc, ExtractionError):
                usage = exc.usage
                if not isinstance(exc, ExtractionResponseError):
                    kind = "request"
            failures = {
                video["source_id"]: {"record_index": index, "reason": fatal_reason}
                for index, video in enumerate(batch)
            }
            if isinstance(exc, BatchIntegrityError) and exc.record_index is not None:
                for failure in failures.values():
                    failure["response_record_index"] = exc.record_index

        if not ollama:
            token_totals.update(usage)
            usage_coverage.update(usage.keys())
        metrics = [f"{label} {usage[name]:,}" for name, label in USAGE_LABELS.items() if name in usage]
        if not ollama:
            print(f"Codex tokens used in batch {batch_number}: {', '.join(metrics) or 'unavailable'}")

        timestamp = datetime.now(UTC).isoformat()
        if kind == "validation":
            validation_failures += len(failures)
        else:
            request_failures += len(failures)
        for source_id, issue in failures.items():
            record = dict(issue, source=source, source_id=source_id, batch_number=batch_number,
                          requested_model=model, requested_reasoning_effort=effort, failed_at=timestamp,
                          retained_previous=source_id in stored, kind=kind)
            if "rating_issues" in issue:
                record["recovery_succeeded"] = False
            prior_failures[source_id] = record
            retained += record["retained_previous"]
            print_failure(record)

        cleared = False
        if accepted:
            if recoveries:
                append_recovery_warnings(warning_path, source, recoveries, batch_number, model, effort, timestamp)
            for video in accepted:
                source_id = video["source_id"]
                refreshed += source_id in stored
                stored[source_id] = video
                provenance[source_id] = dict(fingerprint[source_id], schema_version=video.get("schema_version",1), requested_model=model,
                                             requested_reasoning_effort=effort, extracted_at=timestamp)
                if ollama:
                    provenance[source_id]["provider"] = provider
                cleared |= prior_failures.pop(source_id, None) is not None
            output = dict(stored_artifact, source=source, extracted_at=timestamp,
                          videos=list(stored.values()), provenance=provenance)
            write_json_atomic(output_path, output)
            successful += len(accepted)
            recovered_records += len(recoveries)
            for source_id, recovery in recoveries.items():
                recovered_pairs += len(recovery["rating_issues"])
                print(f"Extraction warning for {source} source ID {source_id}: "
                      "recovered optional evidence after full validation.")
                print_rating_issues(recovery)
            if recoveries:
                print(f"Extraction warnings saved to: {warning_path}")
            print(f"Batch {batch_number} saved {len(accepted)} validated videos")
        if failures or cleared:
            write_json_atomic(failure_path, {"source": source, "failures": list(prior_failures.values())})
        if fatal_reason:
            break

    print("\nExtraction summary")
    print(f"Source: {source}")
    if not ollama:
        print_extraction_settings(model, effort)
    print(f"Previously extracted: {initial_count}")
    print(f"Attempted videos: {attempted}")
    print(f"Successfully extracted: {successful}")
    print(f"New extraction records: {successful - refreshed} | Successful refreshes: {refreshed}")
    print(f"Recovered records: {recovered_records} | Recovered rating pairs: {recovered_pairs}")
    print(f"Attempted transcript-enhanced videos: {attempted_transcripts} | "
          f"Attempted caption-only videos: {attempted - attempted_transcripts} | "
          f"Attempted transcript words: {attempted_words}")
    print(f"Validation failures: {validation_failures}")
    if request_failures:
        print(f"Request failures: {request_failures}")
    if oversized:
        print(f"Oversized inputs skipped before dispatch: {len(oversized)}")
    print(f"Pending extraction: {len(videos) - successful}")
    print(f"Retained previous extractions: {retained}")
    if not ollama:
        print_usage(token_totals, usage_coverage, batches_attempted, attempted)
    if output is not None:
        print(f"Results saved to: {output_path}")
    if validation_failures or request_failures or oversized:
        print(f"Extraction failures saved to: {failure_path}")
        raise ExtractionError(fatal_reason or "Extraction finished with failures. See the saved diagnostics.")
    return output



def add_account_mentions(source, videos, processed, fingerprint, *, data=Path("data")):
    if videos and source in ("instagram", "tiktok"):
        from food_discovery.preprocessing.account_mentions import mentions
        raw_path = data / "raw" / f"{source}.json"
        _, raw = read_records(raw_path, source, optional=True)
        for video in videos:
            key = video["source_id"]
            accounts = mentions(source,raw[key]) if key in raw else processed[key].get("account_mentions",[])
            if accounts:
                from hashlib import sha256
                fingerprint[key]["mention_hash"] = sha256(json.dumps(accounts,sort_keys=True).encode()).hexdigest()
                video["account_mentions"] = accounts
                processed[key]["account_mentions"] = accounts

def mention_fingerprint_audit(source, data=Path("data")):
    """Compare historical request metadata with the exact current account payload."""
    _, processed = read_records(data / "processed" / f"{source}.json", source, optional=True)
    artifact, stored = read_records(data / "extracted" / f"{source}.json", source, optional=True)
    provenance = prior_provenance(artifact, stored)
    videos = [{"source_id": key} for key in processed.keys() & stored.keys()]
    current = {row["source_id"]: {} for row in videos}
    add_account_mentions(source, videos, processed, current, data=data)
    return [
        {"platform": source, "source_id": row["source_id"], "saved": old, "current": new,
         "current_account_count": len(row.get("account_mentions", [])), "strict_pair": False,
         "reason": "Metadata was not pinned by the historical extraction" if old is None else
                   "Current account input differs from the saved digest"}
        for row in sorted(videos, key=lambda row: row["source_id"])
        if (old := provenance.get(row["source_id"], {}).get("mention_hash"))
        != (new := current[row["source_id"]].get("mention_hash"))
    ]


def print_prompt_sizes(batches):
    instruction_chars = len(EXTRACTION_INSTRUCTIONS)
    instruction_bytes = len(EXTRACTION_INSTRUCTIONS.encode("utf-8"))
    schema_bytes = SCHEMA_PATH.read_bytes()
    print("Offline application prompt sizes")
    print(f"Extraction instructions per batch: {instruction_chars:,} characters | "
          f"{instruction_bytes:,} UTF-8 bytes")
    print(f"Separate output schema: {len(schema_bytes.decode('utf-8')):,} characters | "
          f"{len(schema_bytes):,} UTF-8 bytes per request")
    payload_chars = payload_bytes = 0
    for index, batch in enumerate(batches, start=1):
        payload = serialize_videos(batch)
        size = len(payload.encode("utf-8"))
        words = sum(len(video.get("transcript", "").split()) for video in batch)
        payload_chars += len(payload)
        payload_bytes += size
        print(f"Batch {index}: {len(batch)} videos | {words:,} transcript words | "
              f"video input {len(payload):,} characters / {size:,} UTF-8 bytes | "
              f"stdin prompt {instruction_bytes + size:,} UTF-8 bytes")
    print(f"Serialized video input across batches: {payload_chars:,} characters | {payload_bytes:,} UTF-8 bytes")
    print(f"Total application-generated stdin prompt: {len(batches) * instruction_bytes + payload_bytes:,} UTF-8 bytes")
    print("Codex model input tokens are available only from a live request.")


def append_recovery_warnings(path, source, recoveries, batch_number, model, effort, timestamp):
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except FileNotFoundError:
        artifact = {"source": source, "warnings": []}
    except (ValueError, RecursionError):
        raise ExtractionError(f"Could not read existing extraction warnings at {path}.") from None
    if (not isinstance(artifact, dict) or artifact.get("source") != source
            or not isinstance(artifact.get("warnings"), list)):
        raise ExtractionError(f"Invalid extraction warnings at {path}.")
    for source_id, recovery in recoveries.items():
        artifact["warnings"].append(dict(
            recovery, source=source, source_id=source_id, batch_number=batch_number,
            requested_model=model, requested_reasoning_effort=effort, recovered_at=timestamp,
            recovery_succeeded=True,
        ))
    # Persist evidence before replacing the extraction, so a diagnostic write error
    # cannot leave a recovered score removal with no audit entry.
    write_json_atomic(path, artifact)


def print_rating_issues(record):
    for issue in record.get("rating_issues", []):
        print(f"Seller index {issue['seller_index']}, field {issue['field']}: {issue['reason']} "
              f"(rating={issue['rejected_rating']!r}, scale={issue['rejected_rating_scale']!r})")


def print_failure(record):
    label = {"validation": "Extraction validation failed", "request": "Extraction request failed",
             "input": "Extraction input too large"}[record["kind"]]
    print(f"{label}\nSource: {record['source']}\nSource ID: {record['source_id']}\n"
          f"Batch: {record['batch_number']}\nRecord index: {record['record_index']}")
    for key, label in (("response_record_index", "Response record index"), ("seller_index", "Seller index")):
        if key in record:
            print(f"{label}: {record[key]}")
    print(f"Reason: {record['reason']}")
    print_rating_issues(record)
    if record["retained_previous"]:
        print("The previous valid extraction was retained.")


def print_usage(token_totals, usage_coverage, batches_attempted, attempted):
    for name, label in USAGE_LABELS.items():
        covered = usage_coverage[name]
        if covered:
            coverage = "" if covered == batches_attempted else f" (reported by {covered}/{batches_attempted} batches)"
            if name == "total_tokens":
                print(f"Total Codex tokens used: {token_totals[name]:,}{coverage}")
            else:
                print(f"Codex {label} tokens across batches: {token_totals[name]:,}{coverage}")
        elif name == "total_tokens":
            print("Total Codex tokens used: unavailable")
    if attempted and usage_coverage["total_tokens"] == batches_attempted:
        average = token_totals["total_tokens"] / attempted
        print(f"Average Codex tokens per attempted video: {average:,.2f}")
    else:
        print("Average Codex tokens per attempted video: unavailable (incomplete usage)")
