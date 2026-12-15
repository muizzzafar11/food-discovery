import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from food_discovery.core.api_usage import exclusive_lock, write_json_atomic
from food_discovery.extraction.ai_extractor import (
    USAGE_LABELS,
    ExtractionError,
    ExtractionResponseError,
    codex_command,
    extract_food_data,
    extraction_settings,
    print_extraction_settings,
)
from food_discovery.validation.extraction_validator import BatchIntegrityError, validate_extraction


def read_records(path, source, *, collection="videos", optional=False):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if optional:
            return {}
        raise ExtractionError(f"Missing {source} extraction input: {path}") from None
    except (OSError, ValueError):
        raise ExtractionError(f"Could not read the {source} artifact at {path}") from None
    if (not isinstance(payload, dict) or payload.get("source", source) != source
            or not isinstance(payload.get(collection), list)):
        raise ExtractionError(f"Invalid structure or source platform in {path}")
    records = {}
    for record in payload[collection]:
        source_id = record.get("source_id") if isinstance(record, dict) else None
        if (not isinstance(source_id, str) or not source_id.strip() or not source_id.isprintable()
                or source_id in records or record.get("source", source) != source):
            raise ExtractionError(f"Invalid or duplicate source identity in {path}")
        records[source_id] = record
    return records


def run_extraction_pipeline(source, force=False, source_ids=None, batch_size=30):
    if type(batch_size) is not int or batch_size <= 0:
        raise ExtractionError("Batch size must be a positive integer")

    failure_path = Path(f"data/failed/extraction/{source}.json")
    # Serialize runs for this source so retries and forced refreshes cannot overwrite one another.
    try:
        with exclusive_lock(failure_path):
            return extract_source(source, force, source_ids, batch_size, failure_path)
    except OSError:
        raise ExtractionError(f"Could not save or lock local extraction files for {source}.") from None


def extract_source(source, force, source_ids, batch_size, failure_path):
    input_path = Path(f"data/processed/{source}.json")
    output_path = Path(f"data/extracted/{source}.json")
    processed = read_records(input_path, source)
    stored = read_records(output_path, source, optional=True)
    prior_failures = read_records(failure_path, source, collection="failures", optional=True)

    try:
        eligible = {source_id: {"source_id": source_id, "title": video["title"],
                                "description": video["description"]}
                    for source_id, video in processed.items()
                    if video["relevance"]["status"] in ("relevant", "uncertain")}
    except (KeyError, TypeError):
        raise ExtractionError(f"Invalid processed video metadata in {input_path}") from None
    selected = set(source_ids) if source_ids is not None else None
    videos = [video for source_id, video in eligible.items()
              if (source_id in selected if selected is not None else force or source_id not in stored)]
    initial_count = len(stored)
    print(f"Previously extracted videos: {initial_count}")
    print(f"Videos requiring extraction: {len(videos)}")
    if not videos:
        print("No videos to extract.")
        if any(failure.get("retained_previous") for failure in prior_failures.values()):
            print(f"Earlier refresh failures remain in {failure_path}. Retry those IDs with --source-ids.")
        return

    model, effort = extraction_settings()
    command = codex_command(model, effort)
    print_extraction_settings(model, effort)
    total_batches = (len(videos) + batch_size - 1) // batch_size
    print(f"Batch size: {batch_size}")
    print(f"Total batches: {total_batches}")

    token_totals = Counter()
    usage_coverage = Counter()
    attempted = successful = validation_failures = request_failures = retained = batches_attempted = 0
    output = None
    fatal_reason = None
    for offset in range(0, len(videos), batch_size):
        batch = videos[offset:offset + batch_size]
        batch_number = offset // batch_size + 1
        print(f"\nProcessing batch {batch_number}/{total_batches}")
        print(f"Videos in batch: {len(batch)}")
        attempted += len(batch)
        batches_attempted += 1
        usage = {}
        accepted = []
        kind = "validation"
        try:
            result, usage = extract_food_data(batch, command=command)
            accepted, failures = validate_extraction(batch, result, source)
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

        token_totals.update(usage)
        usage_coverage.update(usage.keys())
        metrics = [f"{label} {usage[name]:,}" for name, label in USAGE_LABELS.items() if name in usage]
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
            prior_failures[source_id] = record
            retained += record["retained_previous"]
            print_failure(record)

        cleared = False
        if accepted:
            for video in accepted:
                source_id = video["source_id"]
                stored[source_id] = video
                cleared |= prior_failures.pop(source_id, None) is not None
            output = {"source": source, "extracted_at": timestamp, "videos": list(stored.values())}
            write_json_atomic(output_path, output)
            successful += len(accepted)
            print(f"Batch {batch_number} saved {len(accepted)} validated videos")
        if failures or cleared:
            write_json_atomic(failure_path, {"source": source, "failures": list(prior_failures.values())})
        if fatal_reason:
            break

    print("\nExtraction summary")
    print(f"Source: {source}")
    print_extraction_settings(model, effort)
    print(f"Previously extracted: {initial_count}")
    print(f"Attempted videos: {attempted}")
    print(f"Successfully extracted: {successful}")
    print(f"Validation failures: {validation_failures}")
    if request_failures:
        print(f"Request failures: {request_failures}")
    print(f"Pending extraction: {len(eligible.keys() - stored.keys())}")
    if retained:
        print(f"Failed updates retaining older extractions: {retained}")
    print_usage(token_totals, usage_coverage, batches_attempted, attempted)
    if output is not None:
        print(f"Results saved to: {output_path}")
    if validation_failures or request_failures:
        print(f"Extraction failures saved to: {failure_path}")
        raise ExtractionError(fatal_reason or "Extraction finished with validation failures. Retry the failed videos.")
    return output


def print_failure(record):
    label = "Extraction validation failed" if record["kind"] == "validation" else "Extraction request failed"
    print(f"{label}\nSource: {record['source']}\nSource ID: {record['source_id']}\n"
          f"Batch: {record['batch_number']}\nRecord index: {record['record_index']}")
    for key, label in (("response_record_index", "Response record index"), ("seller_index", "Seller index")):
        if key in record:
            print(f"{label}: {record[key]}")
    print(f"Reason: {record['reason']}")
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
    if usage_coverage["total_tokens"] == batches_attempted:
        average = token_totals["total_tokens"] / attempted
        print(f"Average Codex tokens per attempted video: {average:,.2f}")
    else:
        print("Average Codex tokens per attempted video: unavailable (incomplete usage)")
