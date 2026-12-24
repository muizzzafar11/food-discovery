"""Run and resume the Phase 14A benchmark without invoking the production pipeline."""

import csv
import hashlib
import json
import subprocess
from collections import Counter
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median, quantiles
from time import monotonic, sleep

from food_discovery.ai.ollama_provider import MODELS, OllamaSettings, extract_ollama, request
from food_discovery.benchmark.quality import aggregates, cohort, compare_video, membership, safe, scores
from food_discovery.benchmark.system import (
    HardwareLimit, MemoryWatch, environment, inspect_command, ollama_state, provision_model, service,
)
from food_discovery.core.api_usage import exclusive_lock, write_json_atomic
from food_discovery.core.config import inventory_directory
from food_discovery.extraction.ai_extractor import EXTRACTION_INSTRUCTIONS, SCHEMA_PATH, ExtractionError
from food_discovery.extraction.inputs import plan_inputs, prior_provenance, transcript_inputs
from food_discovery.extraction.observations import attribute_evidence
from food_discovery.pipelines.extraction_pipeline import add_account_mentions, read_records
from food_discovery.pipelines.mapping_pipeline import run_mapping_pipeline
from food_discovery.pipelines.resolution_pipeline import run_resolution_pipeline
from food_discovery.preprocessing.account_mentions import recover_handles
from food_discovery.validation.extraction_validator import validate_extraction, validate_video

ROOT = Path("data/benchmarks/ollama")
SOURCES = ("youtube", "instagram", "tiktok")
ATTEMPTS = 2


def digest(value):
    return hashlib.sha256(value).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def protected_files():
    paths = [p for p in Path("data").rglob("*") if p.is_file() and Path("data/benchmarks") not in p.parents]
    paths.extend(p for p in inventory_directory().rglob("*.json") if p.is_file())
    paths.extend(p for p in (Path(".env"), Path(".env.example"), Path("uv.lock")) if p.is_file())
    # Inventory paths are represented relative to the configured root in report data.
    root = inventory_directory()
    return {("inventory/" + str(p.relative_to(root)) if p.is_relative_to(root) else str(p)):
            digest(p.read_bytes()) for p in sorted(set(paths))}


def baseline():
    entries, references, exclusions, diagnostics = [], {}, [], {}
    for source in SOURCES:
        _, processed = read_records(Path(f"data/processed/{source}.json"), source)
        _, transcripts = read_records(Path(f"data/transcripts/{source}.json"), source, optional=True)
        artifact, saved = read_records(Path(f"data/extracted/{source}.json"), source, optional=True)
        provenance = prior_provenance(artifact, saved)
        videos, pins, stats = plan_inputs(source, processed, saved, provenance,
                                         transcript_inputs(transcripts), source_ids=None, force=True)
        add_account_mentions(source, videos, processed, pins)
        failures, _ = read_records(Path(f"data/failed/extraction/{source}.json"), source,
                                   collection="failures", optional=True)
        warning_path = Path(f"data/warnings/extraction/{source}.json")
        warnings = read(warning_path).get("warnings", []) if warning_path.exists() else []
        diagnostics[source] = {
            "saved_failures": [safe({k: v for k, v in row.items() if k in ("source_id", "kind", "reason")})
                               for row in failures.get("failures", [])],
            "saved_warning_ids": sorted({row["source_id"] for row in warnings}),
            "processed": len(processed), "stored": len(saved), "excluded_by_relevance": stats["irrelevant"],
            "saved_transcripts": len(transcripts), "missing_from_processed": sorted(saved.keys() - processed.keys()),
            "available_reference_files": [
                str(path) for path in sorted(Path("data/baselines/extraction").rglob(f"{source}.json"))
            ],
        }
        for video in videos:
            key = video["source_id"]
            row, old = saved.get(key), provenance.get(key, {})
            pin = pins[key]
            mismatches = [name for name in ("input_hash", "transcript_hash", "transcript_method",
                                           "transcript_language", "mention_hash")
                          if old.get(name) != pin.get(name)]
            reasons = []
            if row is None:
                reasons.append("Missing active reference")
            else:
                if row.get("schema_version") != 2 or old.get("schema_version", 2) != 2:
                    reasons.append("Reference uses a different schema")
                if old.get("provider", "codex") != "codex":
                    reasons.append("Reference provenance identifies a different provider")
                if old.get("transcript_used") and not pin["transcript_used"]:
                    reasons.append("Previously used transcript is unavailable")
                if mismatches:
                    reasons.append("Evidence fingerprint differs: " + ", ".join(mismatches))
                try:
                    checked = deepcopy(row)
                    def strip_attribution(value):
                        if isinstance(value, dict):
                            if "excerpt" in value and "source" in value:
                                for field in ("quality", "start_seconds", "end_seconds"):
                                    value.pop(field, None)
                            for child in value.values():
                                strip_attribution(child)
                        elif isinstance(value, list):
                            for child in value:
                                strip_attribution(child)
                    strip_attribution(checked)
                    validate_video(checked)
                except ValueError as exc:
                    reasons.append(f"Invalid reference: {exc}")
            if reasons:
                exclusions.append({"platform": source, "source_id": key, "reasons": reasons})
            else:
                references[(source, key)] = row
            entries.append({
                "source": source, "input": video, "input_hashes": pin,
                "reference_provenance": old, "paired": not reasons,
                "cohorts": cohort(video, row if not reasons else None),
                "processed": {k: processed[key].get(k) for k in ("title", "description", "account_mentions")},
                "transcript": {k: transcripts.get(key, {}).get(k) for k in (
                    "transcript", "segments", "method", "subtitle_source", "subtitle_source_label")},
            })
    return entries, references, exclusions, diagnostics


def split(entries):
    by_platform = {source: [e for e in entries if e["source"] == source] for source in SOURCES}
    heldout = {(e["source"], e["input"]["source_id"]) for group in by_platform.values()
               for e in sorted(group, key=lambda e: fingerprint(e["input"]))[:round(len(group) * .2)]}
    development = [e for e in entries if entry_key(e) not in heldout]
    first = []
    for feature in ("caption-only", "transcript", "multi-seller", "dish-ratings", "long-transcript"):
        matches = [e for e in development if feature in e["cohorts"] and e not in first]
        if not matches and feature == "long-transcript":
            matches = sorted((e for e in development if e not in first),
                             key=lambda e: -len(e["input"].get("transcript", "")))
        if matches:
            first.append(matches[0])
    return first + [e for e in entries if e not in first], heldout, len(first)


def entry_key(e):
    return e["source"], e["input"]["source_id"]


def within_benchmarks(path):
    if not path.resolve().is_relative_to(Path("data").resolve() / "benchmarks" / "ollama"):
        raise ExtractionError("Benchmark storage must be isolated under data/benchmarks/ollama.")
    return path


def write_rows(directory, rows):
    for source in SOURCES:
        write_json_atomic(directory / "extracted" / f"{source}.json",
                          {"source": source, "videos": [row for key, row in rows.items() if key[0] == source]})


def downstream(directory, rows):
    write_rows(directory, rows)
    started = monotonic()
    mapped = {}
    for source in SOURCES:
        for row in run_mapping_pipeline(source, data_directory=directory)["videos"]:
            mapped[(source, row["source_id"])] = row
    mapped_seconds = monotonic() - started
    started = monotonic()
    resolved = run_resolution_pipeline(data_directory=directory)
    return mapped, resolved, {"mapping_seconds": mapped_seconds, "resolution_seconds": monotonic() - started}


def totals(rows, resolved):
    foods = [food for row in rows.values() for food in row["mapped_unassigned_food_items"]]
    unassigned = len(foods)
    sellers = [seller for row in rows.values() for seller in row["sellers"]]
    foods.extend(food for seller in sellers for food in seller["mapped_food_items"])
    mapped = sum(bool(food["category_id"]) for food in foods)
    evidence = sum(
        len(observation.get("evidence", []))
        for f in foods for observation in (f, *f.get("ratings", []), *f.get("prices", []), *f.get("claims", []))
    ) + sum(len(claim["evidence"]) for seller in sellers for claim in seller.get("claims", []))
    return {
        **{k: v for k, v in resolved.items() if k.startswith("total_")},
        "food_observations": len(foods), "mapped_food": mapped,
        "mapping_coverage": mapped / len(foods) if foods else None,
        "category_only": sum(bool(f["category_id"] and not f["food_id"]) for f in foods),
        "exact_item_mapping": sum(f["match_type"] == "exact_or_alias" for f in foods),
        "unassigned_food": unassigned, "dish_ratings": sum(len(f.get("ratings", [])) for f in foods),
        "prices": sum(len(f.get("prices", [])) for f in foods) + sum(s["price"] is not None for s in sellers),
        "claims": sum(len(f.get("claims", [])) for f in foods) + sum(len(s.get("claims", [])) for s in sellers),
        "evidence": evidence, "events": sum(len(row["events"]) for row in rows.values()),
    }


def verify_protection(pins):
    if protected_files() != pins:
        raise ExtractionError("Protected application artifacts or inventory changed during the benchmark.")


def performance(checkpoints):
    attempts = [attempt for cp in checkpoints for attempt in cp["attempts"]]
    interruptions = [attempt for cp in checkpoints for attempt in cp.get("interruptions", [])]
    complete = [sum(a["seconds"] for a in cp["attempts"]) for cp in checkpoints if cp.get("video")]
    request_seconds = sum(a["seconds"] for a in attempts)
    metrics = [a["metrics"] for a in attempts if a.get("metrics")]
    def sum_known(key):
        values = [m[key] for m in metrics if key in m]
        return sum(values) if values else None
    def rate(tokens, seconds):
        n, t = sum_known(tokens), sum_known(seconds)
        return n / t if n is not None and t else None
    percentiles = quantiles(complete, n=100, method="inclusive") if len(complete) > 1 else []
    per_minute = 60 * len(complete) / request_seconds if request_seconds else None
    ranges = {str(n): [n * median(complete) / 60, n * max(mean(complete), percentiles[89] if percentiles else complete[0]) / 60]
              for n in (10, 45, 100, 500, 1000, 5000, 10000)} if complete else {}
    def mean_tokens(key):
        values = [m[key] for m in metrics if key in m]
        return mean(values) if values else None
    return {
        "attempted": len(checkpoints), "successful": len(complete), "attempts": len(attempts),
        "interrupted_starts": len(interruptions),
        "interrupted_seconds": sum(a["seconds"] for a in interruptions),
        "failed_attempts": sum(bool(a.get("error")) for a in attempts), "extraction_seconds": request_seconds,
        "first_inference_seconds": attempts[0]["seconds"] if attempts else None,
        "first_load_seconds": metrics[0].get("load_duration_seconds") if metrics else None,
        "subsequent_mean_seconds": mean(a["seconds"] for a in attempts[1:]) if len(attempts) > 1 else None,
        "average_seconds": mean(complete) if complete else None, "median_seconds": median(complete) if complete else None,
        "min_seconds": min(complete, default=None), "max_seconds": max(complete, default=None),
        "p90_seconds": percentiles[89] if percentiles else None, "p95_seconds": percentiles[94] if percentiles else None,
        "videos_per_minute": per_minute, "videos_per_hour": per_minute * 60 if per_minute is not None else None,
        "prompt_tokens_per_second": rate("prompt_eval_count", "prompt_eval_duration_seconds"),
        "generation_tokens_per_second": rate("eval_count", "eval_duration_seconds"),
        "input_tokens": sum_known("prompt_eval_count"), "output_tokens": sum_known("eval_count"),
        "average_input_tokens": mean_tokens("prompt_eval_count"), "average_output_tokens": mean_tokens("eval_count"),
        "retry_seconds": sum(a["seconds"] for cp in checkpoints for a in cp["attempts"][1:]),
        "validation_seconds": sum(a.get("validation_seconds", 0) for a in attempts),
        "processing_estimates_minutes": ranges,
    }


def infer(entry, meta, settings, watch, directory, identity):
    key = entry_key(entry)
    path = directory / "checkpoints" / key[0] / f"{fingerprint(key)}.json"
    checkpoint_id = fingerprint({"run": identity, "digest": meta["digest"], "settings": asdict(settings),
                                 "input": entry["input"], "input_hashes": entry["input_hashes"]})
    if path.exists():
        checkpoint = read(path)
        if checkpoint["identity"] != checkpoint_id:
            raise ExtractionError("Checkpoint identity differs. Start a new benchmark run.")
        if checkpoint.get("video") or len(checkpoint["attempts"]) >= ATTEMPTS:
            return checkpoint
    else:
        checkpoint = {"identity": checkpoint_id, "source": key[0], "source_id": key[1], "attempts": []}
    while len(checkpoint["attempts"]) < ATTEMPTS:
        watch()
        start = monotonic()
        attempt = {}
        validation = None
        stopped = None
        try:
            previous = checkpoint["attempts"][-1].get("error", "") if checkpoint["attempts"] else ""
            result, attempt["metrics"] = extract_ollama(
                [entry["input"]], settings, metadata=meta, monitor=watch,
                output_tokens=6144 if "truncated" in previous else 3072,
            )
            validation = monotonic()
            accepted, failures, recovered = validate_extraction([entry["input"]], result, key[0], previous={})
            if failures:
                raise ExtractionError(failures[key[1]]["reason"])
            row = accepted[0]
            if row.get("schema_version") != 2:
                raise ExtractionError("Benchmark requires extraction schema version 2.")
            handle_issues = []
            recover_handles(row, {**entry["processed"], "transcript": entry["transcript"]["transcript"]},
                            {}, handle_issues)
            validate_video(row)
            attribute_evidence(row, entry["processed"], entry["transcript"])
            checkpoint["video"] = row
            attempt["recoveries"] = safe(recovered.get(key[1], {}))
            if handle_issues:
                attempt["recoveries"]["handle_issues"] = safe(handle_issues)
        except HardwareLimit as exc:
            attempt["error"] = str(exc)
            stopped = exc
        except (ValueError, KeyboardInterrupt) as exc:
            attempt["error"] = safe(str(exc)) or "Interrupted"
            if isinstance(exc, ExtractionError) and exc.usage:
                attempt["metrics"] = exc.usage
            if isinstance(exc, KeyboardInterrupt):
                stopped = exc
        finally:
            attempt["seconds"] = monotonic() - start
            if validation is not None:
                attempt["validation_seconds"] = monotonic() - validation
            if stopped is None:
                checkpoint["attempts"].append(attempt)
            else:
                checkpoint.setdefault("interruptions", []).append(attempt)
            write_json_atomic(path, checkpoint)
            if attempt.get("error"):
                write_json_atomic(directory / "failures" / key[0] / path.name,
                                  {k: v for k, v in checkpoint.items() if k != "video"})
        if stopped is not None:
            raise stopped
        if checkpoint.get("video"):
            break
        if all("insufficient memory" in a.get("error", "") for a in checkpoint["attempts"]) and len(checkpoint["attempts"]) == ATTEMPTS:
            raise HardwareLimit("Repeated Ollama out-of-memory failures.")
    return checkpoint


def evaluate(run, manifest, entries, references, models):
    started = monotonic()
    verify_protection(manifest["protected_sha256"])
    comparison = run / "comparison"
    ref, ref_resolved, ref_times = downstream(run / "baseline", references)
    all_refs = {
        (source, row["source_id"]): row for source in SOURCES
        for row in read_records(Path(f"data/extracted/{source}.json"), source, optional=True)[1].values()
    }
    all_ref, all_resolved, all_ref_times = downstream(run / "baseline" / "all-saved", all_refs)
    all_ref_summary = {**totals(all_ref, all_resolved), "videos": len(all_ref),
                       "cross_platform_groups": membership(all_resolved)[2], "times": all_ref_times}
    write_json_atomic(run / "baseline" / "all-saved" / "summary.json", all_ref_summary)
    summary = {"reference_all_active": all_ref_summary,
               "reference": {**totals(ref, ref_resolved), "eligible": len(entries), "paired": len(ref),
                             "historical_prompt_version": "unavailable", "performance": "unavailable",
                             "downstream_times": ref_times}, "models": {},
               "baseline_exclusions": manifest["exclusions"], "artifact_checksums_verified": True,
               "external_inference_cost": 0,
               "offline_enrichment": "Unavailable for independently resolved candidate groups"}
    rows, differences = [], []
    for model in models:
        directory = run / model.replace(":", "-")
        status_path = directory / "status.json"
        status = read(status_path) if status_path.exists() else {"classification": "INCOMPLETE"}
        checkpoints = [read(path) for path in (directory / "checkpoints").glob("*/*.json")]
        lookup = {(c["source"], c["source_id"]): c for c in checkpoints}
        checkpoints = [lookup[key] for e in entries if (key := entry_key(e)) in lookup]
        observed = {(c["source"], c["source_id"]): c["video"] for c in checkpoints if c.get("video")}
        if status.get("classification") == "COMPLETE" and len(checkpoints) != len(entries):
            status.update(classification="INCOMPLETE", reason="Some eligible input checkpoints are absent.")
        mapped, resolved, stage_times = downstream(directory, observed)
        paired_observed = {key: row for key, row in observed.items() if key in ref}
        if paired_observed != observed:
            paired_mapped, paired_resolved, paired_times = downstream(directory / "paired", paired_observed)
        else:
            paired_mapped, paired_resolved, paired_times = mapped, resolved, stage_times
        stats = performance(checkpoints)
        write_json_atomic(directory / "timings.json", {**stats, **stage_times, "paired": paired_times})
        model_rows, translation = [], {}
        for entry in entries:
            key = entry_key(entry)
            cp = lookup.get(key, {})
            item = {"model": model, "platform": key[0], "source_id": key[1], "paired": key in ref,
                    "held_out": list(key) in manifest["held_out"], "cohorts": entry["cohorts"],
                    "status": ("validated" if key in observed else
                               "failed" if len(cp.get("attempts", [])) >= ATTEMPTS else
                               "interrupted" if cp.get("interruptions") else "pending"),
                    "attempts": len(cp.get("attempts", [])),
                    "interrupted_starts": len(cp.get("interruptions", [])), "metrics": {}}
            if key in ref and key in paired_mapped:
                item["metrics"], issues, index_map = compare_video(ref[key], paired_mapped.get(key), entry["input"])
                translation.update({(*key, j): (*key, i) for i, j in index_map.items()})
                differences.extend({"model": model, "platform": key[0], "source_id": key[1], **issue}
                                   for issue in issues)
            model_rows.append(item)
        rows.extend(model_rows)
        ref_edges, ref_mentions, ref_cross = membership(ref_resolved)
        edges, mentions, paired_cross_platform = membership(paired_resolved, translation)
        _, _, cross_platform = membership(resolved)
        stats_by_input = {
            group: performance([lookup[entry_key(e)] for e in entries
                                if group in e["cohorts"] and entry_key(e) in lookup])
            for group in ("caption-only", "short-transcript", "long-transcript")
        }
        model_differences = sum(d["model"] == model for d in differences)
        if status["classification"] == "COMPLETE":
            status["classification"] = (
                "FAIL" if len(observed) != len(entries) else
                "INCOMPLETE" if len(ref) != len(entries) or not entries else
                "REVIEW REQUIRED"
            )
            status["reason"] = (
                "Validated coverage is incomplete." if len(observed) != len(entries) else
                "Source support and unresolved discrepancies require review before replacement."
            )
        model_summary = {
            **status, **totals(mapped, resolved), "cross_platform_groups": cross_platform,
            "reference_cross_platform_groups": ref_cross,
            "paired_cross_platform_groups": paired_cross_platform,
            "paired_downstream": totals(paired_mapped, paired_resolved),
            "paired_resolved_mentions": scores(len(ref_mentions), len(mentions), len(ref_mentions & mentions)),
            "paired_group_edges": scores(len(ref_edges), len(edges), len(ref_edges & edges)),
            "quality": aggregates(model_rows),
            "per_platform": {s: aggregates([r for r in model_rows if r["platform"] == s]) for s in SOURCES},
            "per_cohort": {c: aggregates([r for r in model_rows if c in r["cohorts"]])
                           for c in sorted({c for r in model_rows for c in r["cohorts"]})},
            "held_out_quality": aggregates([r for r in model_rows if r["held_out"]]),
            "manual_review_count": model_differences, "performance": stats,
            "performance_by_input": stats_by_input, "downstream_times": stage_times,
        }
        summary["models"][model] = model_summary
    summary["comparison_seconds"] = monotonic() - started
    write_json_atomic(comparison / "summary.json", summary)
    write_json_atomic(comparison / "per_video.json", rows)
    write_json_atomic(comparison / "discrepancies.json", differences)
    write_json_atomic(comparison / "manual_review.json", sorted(differences, key=lambda d: d["severity"] != "high"))
    write_json_atomic(comparison / "performance.json", {m: s["performance"] for m, s in summary["models"].items()})
    with (comparison / "per_video.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("model", "platform", "source_id", "paired", "status", "attempts", "metric",
                         "reference", "candidate", "matched", "precision", "recall", "f1"))
        for row in rows:
            for kind, counts in row["metrics"].items() or [("", Counter())]:
                s = scores(counts["reference"], counts["candidate"], counts["matched"])
                writer.writerow([*(row[k] for k in ("model", "platform", "source_id", "paired", "status", "attempts")),
                                 kind, *(s[k] for k in ("reference", "candidate", "matched", "precision", "recall", "f1"))])
    def display(value):
        return "Unavailable" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)
    lines = ["# Phase 14A local extraction benchmark", "",
             f"{len(entries)} eligible inputs, {len(ref)} identical-evidence schema-v2 references. "
             "Historical prompt and Ollama-compatible Codex performance measurements are unavailable.", "",
             "| Metric | Codex reference | " + " | ".join(models) + " |",
             "| --- | --- |" + " --- |" * len(models)]
    fields = {
        "Validated videos": ("successful", len(ref)), "Attempted videos": ("attempted", None),
        "Seller F1": ("seller", None), "Seller-scoped food F1": ("food", None),
        "Mapped food observations": ("mapped_food", summary["reference"]["mapped_food"]),
        "Resolved seller mentions": ("total_resolved_mentions", ref_resolved["total_resolved_mentions"]),
        "Resolved seller groups": ("total_resolved_sellers", ref_resolved["total_resolved_sellers"]),
        "Dish ratings": ("dish_ratings", summary["reference"]["dish_ratings"]),
        "Prices": ("prices", summary["reference"]["prices"]), "Claims": ("claims", summary["reference"]["claims"]),
        "Evidence entries": ("evidence", summary["reference"]["evidence"]),
        "Interrupted starts": ("interrupted_starts", None), "Failed attempts": ("failed_attempts", None), "Average seconds per successful video": ("average_seconds", None),
        "Generation tokens/second": ("generation_tokens_per_second", None), "Manual review entries": ("manual_review_count", None),
        "Classification": ("classification", "Reference"),
    }
    for label, (key, base_value) in fields.items():
        vals = []
        for s in summary["models"].values():
            if key in ("seller", "food"):
                value = s["quality"].get(key, {}).get("f1") if s["performance"]["successful"] else None
            elif key in s["paired_downstream"]:
                value = s["paired_downstream"][key] if s["performance"]["successful"] else None
            else:
                value = s.get(key, s["performance"].get(key))
            vals.append(value)
        lines.append("| " + " | ".join(map(display, (label, base_value, *vals))) + " |")
    if manifest["exclusions"]:
        lines.extend(["", "## Excluded from strict pairing", ""])
        lines.extend(f"- {r['platform']} `{r['source_id']}` — {'; '.join(r['reasons'])}"
                     for r in manifest["exclusions"])
    lines.extend(["", "## Review and interpretation", "",
                  "Per-platform and cohort scores, resolutions by actual mention membership, CPU/GPU residency where "
                  "reported, per-attempt timing, and hardware limits are included in the JSON files.",
                  "Scale estimates use median to the higher of mean and P90 successful latency under similar workloads. "
                  "They exclude model pulls, manual review and downstream processing.",
                  "A phrase match establishes textual presence. Attribution and factual support still require review.",
                  "Cached enrichment cannot be compared without a verified link to the recomputed seller identities.",
                  "The benchmark does not authorize switching the default provider."])
    for m, s in summary["models"].items():
        lines.append(f"- **{m}** — {s.get('reason', s['classification'])}")
        speed = s["performance"]
        memory = s.get("memory", {})
        lines.append(
            f"  Validated {speed['successful']} of {speed['attempted']} attempted. "
            f"Sampled peak Ollama RSS {display(memory.get('peak_ollama_rss_bytes'))} bytes. "
            f"Peak additional swap {display(memory.get('peak_additional_swap_bytes'))} bytes."
        )
        for source, metrics in s["per_platform"].items():
            if metrics:
                lines.append(f"  - {source} seller F1 {display(metrics.get('seller', {}).get('f1'))}, "
                             f"food F1 {display(metrics.get('food', {}).get('f1'))}.")
        if speed["processing_estimates_minutes"]:
            lines.extend(["", "| Videos | Estimated minutes |", "| --- | --- |"])
            for count, (low, high) in speed["processing_estimates_minutes"].items():
                lines.append(f"| {count} | {low:.0f}–{high:.0f} |")
            lines.append("")
    for issue in differences[:8]:
        lines.append(f"- {issue['model']} {issue['platform']} `{issue['source_id']}` — "
                     f"{issue['difference']} {issue['field']} at {safe(issue['scope'])}")
    (comparison / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Report: {comparison / 'report.md'}", flush=True)
    return summary


def run_model(run, model, entries, identity, pilot_count, binary, installation, version):
    directory = run / model.replace(":", "-")
    status = {"classification": "INCOMPLETE", "ollama_version": version, "installation_seconds": installation}
    start = monotonic()
    watch = MemoryWatch()
    owns_model = False
    try:
        meta = provision_model(binary, model)
        status.update(model=meta)
        settings = OllamaSettings.from_env(model)
        status["settings"] = asdict(settings)
        watch()
        initial = ollama_state()
        if not initial["running"] or initial["loaded"]:
            raise ExtractionError("The local server must be reachable and idle before the model starts.")
        success = 0
        for i, entry in enumerate(entries, 1):
            loaded = ollama_state()
            if not loaded["running"] or any(row.get("name") != model for row in loaded["loaded"]):
                raise ExtractionError("Another Ollama workload appeared or the local daemon became unavailable.")
            if not owns_model and loaded["loaded"]:
                raise ExtractionError("The requested model was loaded by another Ollama workload.")
            if any(inspect_command("pgrep", "-x", name) for name in ("whisper-cli", "whisper")):
                raise ExtractionError("A Whisper transcription workload is active.")
            owns_model = True
            checkpoint = infer(entry, meta, settings, watch, directory, identity)
            success += bool(checkpoint.get("video"))
            elapsed = monotonic() - start
            attempts = checkpoint["attempts"]
            seconds = sum(a["seconds"] for a in attempts)
            inference = attempts[-1].get("metrics", {}) if attempts else {}
            duration = inference.get("eval_duration_seconds")
            rate = inference.get("eval_count", 0) / duration if duration else None
            growth = watch.growth(watch.samples[-1]) if watch.samples else None
            print(f"{model} {entry['source']} {i}/{len(entries)} | {success} validated, "
                  f"{i - success} failed | {elapsed:.1f}s session | {seconds:.1f}s video | "
                  f"{f'{rate:.1f} tokens/s' if rate is not None else 'rate unavailable'} | "
                  f"{f'{growth / 1024**2:.0f} MiB added swap' if growth is not None else 'swap unavailable'} | "
                  f"{'pilot' if i <= pilot_count else 'full'}", flush=True)
            if i == pilot_count and not success:
                raise ExtractionError("Pilot produced no validated records after bounded retries.")
            if i == 1 or i == pilot_count:
                state = ollama_state()
                status["residency"] = [{k: row.get(k) for k in ("name", "size", "size_vram", "context_length")}
                                       for row in state.get("loaded", [])]
                write_json_atomic(directory / "status.json", status)
        status["classification"] = "COMPLETE"
    except HardwareLimit as exc:
        status.update(classification="HARDWARE LIMITED", reason=str(exc))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        status["reason"] = safe(str(exc))
    except KeyboardInterrupt:
        status["reason"] = "Interrupted. Resume to continue from atomic checkpoints."
        raise
    finally:
        if owns_model:
            try:
                loaded = request("/api/ps").get("models", [])
                if any(row.get("name") == model for row in loaded):
                    request("/api/generate", payload={"model": model, "keep_alive": 0, "stream": False})
                for _ in range(10):
                    if not any(row.get("name") == model for row in request("/api/ps").get("models", [])):
                        status["unload_verified"] = True
                        break
                    sleep(0.5)
                else:
                    status["unload_verified"] = False
            except ExtractionError as exc:
                status["unload_verified"] = False
                status["unload_error"] = str(exc)
        status["memory"] = watch.report()
        status["session_seconds"] = monotonic() - start
        write_json_atomic(directory / "status.json", status)
    return status


def benchmark(args):
    started = monotonic()
    env = environment()
    pins = protected_files()
    entries, refs, exclusions, diagnostics = baseline()
    entries, heldout, pilot = split(entries)
    manifest = {
        "protected_sha256": pins, "prompt_sha256": digest(EXTRACTION_INSTRUCTIONS.encode()),
        "schema_sha256": digest(SCHEMA_PATH.read_bytes()), "schema_version": 2,
        "implementation_sha256": {
            p.name: digest(p.read_bytes()) for p in (
                *Path(__file__).parent.glob("*.py"),
                Path("src/food_discovery/ai/ollama_provider.py"),
                Path("src/food_discovery/pipelines/extraction_pipeline.py"),
            )
        },
        "eligible": len(entries), "paired": len(refs), "held_out": sorted(map(list, heldout)),
        "pilot": [entry_key(e) for e in entries[:pilot]], "exclusions": exclusions, "sources": diagnostics,
        "inputs": [{k: e[k] for k in ("source", "input_hashes", "reference_provenance", "cohorts", "paired")}
                   | {"source_id": e["input"]["source_id"], "serialized_hash": fingerprint(e["input"])}
                   for e in entries],
    }
    if args.dry_run:
        print(json.dumps({"environment": env, "manifest": manifest}, indent=2))
        return 0
    report_only = args.command == "benchmark-report"
    with exclusive_lock(within_benchmarks(ROOT / "benchmark.json")):
        existing = sorted(ROOT.glob("*/manifest.json"))
        if args.resume or report_only:
            if not existing:
                raise ExtractionError("No benchmark run is available.")
            run = existing[-1].parent
            saved = read(run / "manifest.json")
            models = saved.pop("models")
            current = dict(manifest)
            if report_only:
                # Recompute diagnostics against the recorded outputs after
                # reporting code changes. Inference resumes remain strict.
                saved.pop("implementation_sha256", None)
                current.pop("implementation_sha256", None)
            if fingerprint(saved) != fingerprint(current):
                raise ExtractionError("The benchmark manifest differs from the saved run. Start a fresh run.")
        else:
            run = within_benchmarks(ROOT / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
            models = [args.model] if args.model else list(MODELS)
            write_json_atomic(run / "manifest.json", {**manifest, "models": models})
            write_json_atomic(run / "environment.json", env)
        if not report_only:
            try:
                with service() as (binary, installation, version):
                    limit = None
                    for model in models:
                        if limit is not None:
                            status_path = run / model.replace(":", "-") / "status.json"
                            if not status_path.exists() or read(status_path)["classification"] != "COMPLETE":
                                write_json_atomic(status_path, {
                                    "classification": "HARDWARE LIMITED",
                                    "reason": f"Skipped loading after {limit} exceeded the hardware safety budget.",
                                })
                            continue
                        status = run_model(run, model, entries, fingerprint(manifest), pilot, binary, installation, version)
                        if status["classification"] == "HARDWARE LIMITED":
                            limit = model
            except (ValueError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
                for model in models:
                    path = run / model.replace(":", "-") / "status.json"
                    if not path.exists():
                        write_json_atomic(path, {"classification": "INCOMPLETE",
                                                 "reason": safe(str(exc)) or "Interrupted"})
                print(safe(str(exc)) or "Interrupted", flush=True)
        summary = evaluate(run, manifest, entries, refs, models)
        write_json_atomic(run / "verification.json", {
            "checksums_verified": True, "environment_after": environment(),
            "command_seconds": monotonic() - started,
        })
        return int(any(s["classification"] in ("INCOMPLETE", "HARDWARE LIMITED")
                       for s in summary["models"].values()))


def add_commands(commands):
    commands.add_parser("ai-system-check", help="Inspect local hardware and Ollama availability")
    setup = commands.add_parser("setup-ollama", help="Set up Ollama and approved local models")
    setup.add_argument("--model", choices=MODELS)
    action = commands.add_parser("benchmark-extraction", help="Run isolated local extraction benchmarks")
    mode = action.add_mutually_exclusive_group()
    mode.add_argument("--model", choices=MODELS)
    mode.add_argument("--all-models", action="store_true")
    mode.add_argument("--resume", action="store_true")
    action.add_argument("--dry-run", action="store_true")
    commands.add_parser("benchmark-report", help="Refresh the latest isolated benchmark report")


def dispatch(args):
    if args.command == "ai-system-check":
        print(json.dumps(environment(), indent=2))
        return 0
    if args.command == "setup-ollama":
        with exclusive_lock(within_benchmarks(ROOT / "benchmark.json")):
            with service() as (binary, installation, version):
                for model in (args.model,) if args.model else MODELS:
                    record = provision_model(binary, model)
                    write_json_atomic(ROOT / "setup" / f"{model.replace(':', '-')}.json",
                                      {**record, "installation_seconds": installation, "ollama_version": version})
                    print(json.dumps(record, indent=2))
        return 0
    args.resume = getattr(args, "resume", False)
    args.dry_run = getattr(args, "dry_run", False)
    return benchmark(args)
