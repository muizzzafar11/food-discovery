"""Check the evidence carried forward by mapping and pin generated batch inputs."""
import hashlib
import json
from pathlib import Path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def original(row):
    if isinstance(row, dict):
        return {k:original(v) for k,v in row.items() if not k.startswith("mapped_")}
    if isinstance(row, list):
        return [original(v) for v in row]
    return row


def mapping_revision():
    from food_discovery.core.config import inventory_directory
    from food_discovery.mapping import inventory_mapper
    from food_discovery.matching import normalization
    from food_discovery.pipelines import mapping_pipeline

    root = inventory_directory()
    files = [Path(module.__file__) for module in (inventory_mapper, normalization, mapping_pipeline)]
    files += [root / name for name in ("master_food_inventory.json", "phase13_food_items.json",
                                      "master_seller_inventory.json", "master_location_inventory.json")]
    pins = {path.name: digest(path) if path.is_file() else None for path in files}
    return hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()


def mapping_state(extraction, mapped):
    if not mapped.exists() or not extraction.exists():
        return "missing_dependency"
    new, old = (json.loads(p.read_text()) for p in (extraction, mapped))
    if old.get("mapping_revision") != mapping_revision():
        return "stale"
    if new.get("provenance", {}) != old.get("provenance", {}):
        return "stale"
    return "current" if original(old["videos"]) == new["videos"] else "stale"


def verify_pins(manifest, base):
    from food_discovery.database.import_artifacts import InvalidBatch
    for name, expected in manifest.get("checksums", {}).items():
        path = (base / name).resolve()
        if not path.is_file() or digest(path) != expected:
            raise InvalidBatch(f"Batch input changed since manifest creation: {Path(name).name}")


def processing_state(data, source):
    raw_path = data/"raw"/f"{source}.json"
    processed_path = data/"processed"/f"{source}.json"
    if not raw_path.is_file() or not processed_path.is_file():
        return "missing_dependency"
    raw, processed = [json.loads(path.read_text()) for path in (raw_path,processed_path)]
    if expected := processed.get("raw_sha256"):
        return "current" if digest(raw_path) == expected else "stale"
    if raw.get("collected_at") != processed.get("collected_at"):
        return "stale"
    return "legacy_timestamp_only"


def extraction_pending(data, source):
    """Reuse extraction's actual relevance and content fingerprint decisions, without dispatch."""
    from food_discovery.extraction.inputs import plan_inputs, prior_provenance, transcript_inputs
    from food_discovery.pipelines.extraction_pipeline import read_records
    processed_path = data/"processed"/f"{source}.json"
    if not processed_path.exists():
        return None
    _, processed = read_records(processed_path,source)
    artifact, extracted = read_records(data/"extracted"/f"{source}.json",source,optional=True)
    _, transcripts = read_records(data/"transcripts"/f"{source}.json",source,optional=True)
    pending, _, _ = plan_inputs(source,processed,extracted,prior_provenance(artifact,extracted),
                                transcript_inputs(transcripts),source_ids=None,force=False)
    return len(pending)
