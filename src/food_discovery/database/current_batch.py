"""Build and preview a manifest for the current application artifacts."""

from collections import Counter
from os.path import relpath
from pathlib import Path

from food_discovery.core.api_usage import write_json_atomic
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
    describe_batch(read_batch(manifest, output.parent, require_current=True))
    write_json_atomic(output, manifest)
    return output


def describe_batch(batch):
    """Count input evidence using the importer's field conversions, without connecting to PostgreSQL."""
    metadata, videos, groups, assignments, by_resolver, enriched = batch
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
    print(f"Events: {counts['events']}")
    print(f"Eligible Google lookup outcomes: {sum(lookups.values())}")
    for outcome, count in sorted(lookups.items()):
        print(f"  {outcome}: {count}")
    print("Insert, update, identity conflict and active provider link counts require a database import.")
