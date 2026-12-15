"""Read an explicit batch of existing pipeline artifacts."""
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from uuid import UUID


class InvalidBatch(ValueError):
    """An input error whose message is safe to print without showing record data."""


def read_json(path, kind):
    try:
        return json.loads(path.resolve().read_text(encoding="utf-8"), parse_float=Decimal)
    except (OSError, ValueError) as exc:
        raise InvalidBatch(f"Cannot read {kind} JSON.") from exc


def artifact_videos(paths, base, kind, *, require_named_sources=False):
    videos = {}
    for filename in paths:
        artifact = read_json(base / identifier(filename), kind)
        platform = identifier(artifact["source"])
        if require_named_sources and Path(filename).stem != platform:
            raise InvalidBatch(f"The {kind} artifact source does not match its filename.")
        for video in array(artifact["videos"]):
            key = platform, identifier(video["source_id"])
            if key in videos or video.get("source", platform) != platform:
                raise InvalidBatch(f"Duplicate or inconsistent source in {kind} JSON.")
            videos[key] = video
    return videos


def array(value):
    if not isinstance(value, list):
        raise InvalidBatch("Expected a JSON array in the import artifacts.")
    return value


def identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise InvalidBatch("Expected a nonempty identifier in the import artifacts.")
    return value


def resolved_id(row):
    try:
        value = UUID(row["seller_id"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise InvalidBatch("Invalid resolver UUID.") from exc
    if value.version != 5:
        raise InvalidBatch("Expected a resolver UUID5.")
    return value


def group_rows(artifact):
    groups = {}
    for row in array(artifact["sellers"]):
        key = resolved_id(row)
        if key in groups:
            raise InvalidBatch("Duplicate resolver UUID.")
        groups[key] = row
    return groups


def resolution_mentions(artifact, groups, mapped, *, require_current=False):
    """Bind resolver snapshots to positions in this extraction, including unique reordered rows."""
    def evidence(seller):
        return (
            {key: value for key, value in seller.items() if not key.startswith("mapped_")},
            seller["mapped_location"]["location_id"],
        )

    assignments = {}
    for resolver, mentions in [
        *((key, row["mentions"]) for key, row in groups.items()),
        (None, artifact["unresolved_sellers"]),
    ]:
        for mention in array(mentions):
            key = mention["source"], mention["source_id"]
            if key not in mapped:
                if require_current:
                    raise InvalidBatch("Resolution includes a mention absent from the mapped artifacts.")
                continue
            current = mapped[key]["sellers"]
            snapshot = evidence(mention["seller"])
            position = mention["seller_index"]
            if type(position) is not int or position < 0:
                raise InvalidBatch("Invalid resolver mention position.")
            if position >= len(current) or evidence(current[position]) != snapshot:
                matches = [index for index, seller in enumerate(current) if evidence(seller) == snapshot]
                if len(matches) != 1:
                    raise InvalidBatch("Resolution snapshots do not match the mapped extraction.")
                position = matches[0]
            mention_key = key, position
            if mention_key in assignments:
                raise InvalidBatch("Multiple resolution outcomes for one mention.")
            assignments[mention_key] = resolver
    by_resolver = defaultdict(list)
    for mention, resolver in assignments.items():
        if resolver is not None:
            by_resolver[resolver].append(mention)
    return assignments, by_resolver


def load_batch(path: Path):
    """Read processed metadata, mapped extraction, and optional resolution and enrichment."""
    return read_batch(read_json(path, "batch manifest"), path.parent)


def read_batch(manifest, base, *, require_current=False):
    if (not isinstance(manifest, dict) or not {"processed", "mapped"} <= manifest.keys()
            or manifest.keys() - {"processed", "mapped", "resolved", "enriched"}):
        raise InvalidBatch("Invalid batch manifest fields. Supply processed and mapped arrays.")
    try:
        mapped_paths = array(manifest["mapped"])
        mapped = artifact_videos(mapped_paths, base, "mapped", require_named_sources=require_current)
        metadata = artifact_videos(array(manifest["processed"]), base, "processed",
                                   require_named_sources=require_current)
        if not mapped or mapped.keys() - metadata.keys():
            raise InvalidBatch("Each mapped source record must have matching processed metadata.")
        for video in mapped.values():
            for seller in array(video["sellers"]):
                food_mappings(seller, "food_items", "mapped_food_items")
            food_mappings(video, "unassigned_food_items", "mapped_unassigned_food_items")
            array(video["events"])
        enriched = read_json(base / identifier(manifest["enriched"]), "enriched") if "enriched" in manifest else None
        resolved = read_json(base / identifier(manifest["resolved"]), "resolved") if "resolved" in manifest else enriched
        groups = group_rows(resolved) if resolved is not None else {}
        assignments, by_resolver = ({}, {}) if resolved is None else resolution_mentions(
            resolved, groups, mapped, require_current=require_current
        )
        lookups = group_rows(enriched) if enriched is not None else {}
        if require_current or (resolved is not None and "sources" in resolved):
            sources = {source for source, _ in mapped}
            declared = set(array(resolved["sources"]))
            if require_current:
                sources = {Path(filename).stem for filename in mapped_paths}
            if not sources <= declared or (require_current and sources != declared):
                raise InvalidBatch("Resolved seller sources do not match the selected mapped artifacts.")
            if len(assignments) != sum(len(video["sellers"]) for video in mapped.values()):
                raise InvalidBatch("Resolution is missing outcomes for mapped seller mentions.")
            if enriched is not None and "resolved" in manifest:
                compare_enrichment(resolved, groups, enriched, lookups)
        return metadata, mapped, groups, assignments, by_resolver, lookups
    except (KeyError, TypeError, AttributeError) as exc:
        raise InvalidBatch("Invalid structure in the processed, mapped, resolved or enriched artifacts.") from exc


def compare_enrichment(resolved, groups, enriched, lookups):
    """The combined enriched artifact must carry the same resolution snapshot."""
    for key in ("sources", "resolved_at", "unresolved_sellers"):
        if resolved.get(key) != enriched.get(key):
            raise InvalidBatch("Enrichment does not match the current resolution snapshot.")
    if groups.keys() != lookups.keys() or any(
        any(lookups[key].get(field) != value for field, value in group.items())
        for key, group in groups.items()
    ):
        raise InvalidBatch("Enrichment does not match the current resolved seller groups.")


def food_mappings(record, names_key, mapped_key):
    """Align mappings with reported dish strings and reject stale positional mappings."""
    names = array(record[names_key])
    mappings = array(record.get(mapped_key, [{"raw_name": name} for name in names]))
    if names != [row["raw_name"] for row in mappings]:
        raise InvalidBatch("Food mappings do not match the reported dishes.")
    for name in names:
        identifier(name)
    return mappings
