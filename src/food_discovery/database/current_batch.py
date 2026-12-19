"""Build and preview a manifest for the current application artifacts."""

from collections import Counter
from os.path import relpath
from pathlib import Path

from food_discovery.core.api_usage import write_json_atomic
from food_discovery.core.config import inventory_directory
from food_discovery.discovery.creator_inventory import CREATOR_FILE, EMPTY, read_optional, validate_manual
from food_discovery.database.import_artifacts import InvalidBatch, food_mappings, load_batch, read_batch
from food_discovery.database.import_identity import group_identity
from food_discovery.database.importer import content_values, event_values, google_outcome, mention_values


def build_current_batch(data_dir=Path("data")):
    """Validate the current pipeline inputs before replacing the generated manifest."""
    paths = sorted((data_dir / "mapped").glob("*.json"))
    if not paths:
        raise InvalidBatch("No current mapped JSON artifacts were found.")
    output = data_dir / "batches/current.json"
    manifest = {
        "processed": [relpath(data_dir / "processed" / path.name, output.parent) for path in paths],
        "mapped": [relpath(path, output.parent) for path in paths],
        "resolved": "../resolved/sellers.json",
    }
    if (data_dir / "enriched/sellers.json").exists():
        manifest["enriched"] = "../enriched/sellers.json"
    manual = validate_manual(read_optional(inventory_directory() / CREATOR_FILE, EMPTY))
    if manual["creators"]:
        manifest["verified_creators"] = [
            dict(id=row["id"], display_name=row["display_name"], classification=row.get("classification"),
                 profiles=[dict(source=p["source"], author_id=p["author_id"]) for p in row["profiles"]])
            for row in sorted(manual["creators"], key=lambda row: row["id"])
        ]
    from food_discovery.database.freshness import digest, mapping_revision, mapping_state
    from food_discovery.discovery.review_duplicates import manual_groups
    files = [*paths, *(data_dir / "processed" / p.name for p in paths), data_dir / "resolved/sellers.json"]
    if "enriched" in manifest:
        files.append(data_dir / "enriched/sellers.json")
    for path in (data_dir / "extracted").glob("*.json"):
        if path.stem not in ("youtube","instagram","tiktok"):
            continue
        if mapping_state(path, data_dir / "mapped" / path.name) != "current":
            raise InvalidBatch(f"Stale or missing mapped evidence for {path.stem}. Run map and resolve.")
        from food_discovery.database.freshness import extraction_pending
        from food_discovery.database.freshness import processing_state
        if processing_state(data_dir,path.stem) == "stale":
            raise InvalidBatch(f"Raw inputs changed for {path.stem}. Run process before building a batch.")
        if extraction_pending(data_dir,path.stem):
            raise InvalidBatch(f"Stale extraction inputs for {path.stem}. Review extract --dry-run.")
        files.append(path)
        for stage in ("raw","transcripts"):
            dependency = data_dir / stage / path.name
            if dependency.is_file():
                files.append(dependency)
                if stage == "transcripts" or (stage == "raw" and path.stem in ("instagram", "tiktok")):
                    manifest.setdefault(stage, []).append(relpath(dependency, output.parent))
    inv_dir = inventory_directory()
    files.extend(path for path in inv_dir.glob("*.json") if path.is_file())
    if groups := manual_groups():
        manifest["review_groups"] = groups
    for p in files:
        if not p.is_file():
            raise InvalidBatch(f"Cannot read {p.parent.name} JSON.")
    manifest["mapping_revision"] = mapping_revision()
    manifest["checksums"] = {relpath(p.resolve(),output.parent.resolve()):digest(p) for p in files}
    describe_batch(read_batch(manifest, output.parent, require_current=True))
    write_json_atomic(output, manifest)
    return output


def describe_batch(batch):
    """Count input evidence using the importer's field conversions, without connecting to PostgreSQL."""
    metadata, videos, groups, assignments, by_resolver, enriched, creators = batch
    content_counts = Counter()
    authors = set()
    counts = Counter()
    lookup_outcomes = Counter()
    for key, video in videos.items():
        platform, _ = key
        content_counts[platform] += 1
        try:
            fields = content_values(metadata[key])
            if fields["author_external_id"] is not None:
                authors.add((platform, fields["author_external_id"]))
            foods = food_mappings(video, "unassigned_food_items", "mapped_unassigned_food_items")
            counts["unassigned_foods"] += len(foods)
            foods = list(foods)
            for position, mention in enumerate(video["sellers"]):
                mention_values(mention)
                foods.extend(food_mappings(mention, "food_items", "mapped_food_items"))
                member = key, position
                if member in assignments:
                    if assignments[member] is None:
                        counts["unresolved"] += 1
                    else:
                        counts["resolved_mentions"] += 1
                else:
                    counts["without_resolution"] += 1
            for food in foods:
                counts["foods"] += 1
                for field in ("ratings","prices","claims","evidence"):
                    counts[field] += len(food.get(field, []))
                if food.get("food_id") is not None or food.get("category_id") is not None:
                    counts["mapped_foods"] += 1
            for event in video["events"]:
                event_values(event)
                counts["events"] += 1
            counts["mentions"] += len(video["sellers"])
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            detail = str(exc) if isinstance(exc, InvalidBatch) else "Invalid field or date in the import evidence."
            raise InvalidBatch(f"{platform} content failed validation. {detail}") from exc

    for resolver, members in by_resolver.items():
        try:
            group_identity(groups[resolver], members, videos)
            counts["cross_platform_sellers"] += len({key[0] for key, _ in members}) > 1
            if resolver in enriched and (decision := google_outcome(enriched[resolver])) is not None:
                lookup_outcomes[decision[1]["outcome"]] += 1
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            detail = str(exc) if isinstance(exc, InvalidBatch) else "Invalid seller group or provider lookup fields."
            raise InvalidBatch(detail) from exc
    counts["resolved_sellers"] = len(by_resolver)
    counts["verified_creators"] = len(creators)
    counts["verified_creator_profiles"] = sum(len(creator["profiles"]) for creator in creators)
    return content_counts, Counter(platform for platform, _ in authors), counts, lookup_outcomes


def preview_batch(path):
    content, authors, counts, lookups = describe_batch(load_batch(path))
    print("Validated batch input counts. No database connection was opened.")
    for platform, count in sorted(content.items()):
        print(f"{platform}: {count} content records, {authors[platform]} creators")
    print(f"Total content: {sum(content.values())}; creators: {sum(authors.values())}")
    print(f"Seller mentions: {counts['mentions']}; resolved by pipeline: {counts['resolved_mentions']}; "
          f"explicitly unresolved: {counts['unresolved']}; without a resolution outcome: {counts['without_resolution']}")
    print(f"Resolved seller groups: {counts['resolved_sellers']}; cross-platform groups: {counts['cross_platform_sellers']}")
    print(f"Food observations: {counts['foods']}; mapped to an item or category: {counts['mapped_foods']}; "
          f"unmapped: {counts['foods'] - counts['mapped_foods']}; unassigned: {counts['unassigned_foods']}")
    print(f"Dish ratings: {counts['ratings']} | prices: {counts['prices']} | food claims: {counts['claims']} | food evidence: {counts['evidence']}")
    print(f"Events: {counts['events']}")
    print(f"Eligible Google lookup outcomes: {sum(lookups.values())}")
    for outcome, count in sorted(lookups.items()):
        print(f"  {outcome}: {count}")
    print(f"Verified creator identities: {counts['verified_creators']}; "
          f"verified profile associations: {counts['verified_creator_profiles']}")
    print("Insert, update, identity conflict and active provider link counts require a database import.")
