"""Transactional PostgreSQL import of explicitly selected, eligible JSON artifacts."""
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from food_discovery.database.import_artifacts import InvalidBatch, array, food_mappings, identifier, load_batch
from food_discovery.database.import_identity import continuity, previous_mentions, resolve_groups
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.enrichment.associations import STATUSES
from food_discovery.enrichment.candidate_mapper import street_line
from food_discovery.mapping.inventory_mapper import normalize
from food_discovery.resolution.seller_resolver import get_address_key

GOOGLE = "google_places"


class BatchWriter:
    """Count changed and unchanged rows while applying explicit, field-level upserts."""

    def __init__(self, db, *, preserve_existing=False):
        self.db = db
        self.preserve_existing = preserve_existing
        self.counts = Counter()

    def upsert(self, table, key, fields, *, returning=None, keep_existing=False):
        columns = [*key, *fields]
        identifiers = sql.SQL(", ").join(map(sql.Identifier, columns))
        keys = sql.SQL(", ").join(map(sql.Identifier, key))
        statement = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) ").format(
            sql.Identifier(table), identifiers, sql.SQL(", ").join(sql.Placeholder() for _ in columns), keys,
        )
        if fields and not keep_existing:
            updates = sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(col)) for col in fields)
            changed = sql.SQL(" OR ").join(
                sql.SQL("{0}.{1} IS DISTINCT FROM EXCLUDED.{1}").format(sql.Identifier(table), sql.Identifier(col))
                for col in fields
            )
            statement += sql.SQL("DO UPDATE SET {} WHERE {}").format(updates, changed)
        else:
            statement += sql.SQL("DO NOTHING")
        if returning:
            statement += sql.SQL(" RETURNING {}").format(sql.Identifier(returning))
        cursor = self.db.execute(statement, (*key.values(), *fields.values()))
        self.counts["imported" if cursor.rowcount else "unchanged"] += 1
        if returning:
            row = cursor.fetchone()
            if row is None:
                predicate = sql.SQL(" AND ").join(sql.SQL("{} = %s").format(sql.Identifier(col)) for col in key)
                row = self.db.execute(
                    sql.SQL("SELECT {} FROM {} WHERE {}").format(
                        sql.Identifier(returning), sql.Identifier(table), predicate,
                    ), tuple(key.values()),
                ).fetchone()
            return row[returning]

    def remove_obsolete(self, table, source_id, count):
        predicate = sql.SQL(" FROM {} WHERE source_content_id = %s AND position >= %s").format(sql.Identifier(table))
        if self.preserve_existing:
            if self.db.execute(sql.SQL("SELECT 1") + predicate + sql.SQL(" LIMIT 1"), (source_id, count)).fetchone():
                raise InvalidBatch(f"Import would remove existing {table} rows. Batch rolled back.")
            return
        cursor = self.db.execute(sql.SQL("DELETE") + predicate, (source_id, count))
        self.counts["removed"] += cursor.rowcount


def import_inventories(writer):
    """Upsert current inventory definitions and keep IDs that older evidence still references."""
    inventories = load_inventories()
    for kind, collection, table, fields in [
        ("source", "sources", "source_platforms", {"name": "name", "enabled": "enabled"}),
        ("location", "locations", "geographies", {
            "name": "name", "kind": "kind", "parent_id": "parent_id", "active_for_discovery": "active_for_discovery",
        }),
        ("seller", "seller_types", "seller_types", {"name": "name", "parent_id": "parent_type_id"}),
        ("food", "categories", "food_categories", {"name": "name"}),
        ("food", "items", "food_items", {
            "name": "name", "category_id": "category_id", "parent_id": "parent_item_id", "status": "status",
        }),
    ]:
        for row in inventories[f"master_{kind}_inventory.json"][collection]:
            writer.upsert(table, {"id": row["id"]}, {column: row[field] for column, field in fields.items()})


def temporal(value):
    """Keep calendar dates separate from timezone-aware instants."""
    if value is None:
        return None, None
    if len(value) == 10:
        return date.fromisoformat(value), None
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("Expected a timestamp with timezone.")
    return None, instant


def reported_number(row, field):
    value = row.get(field)
    if value is None or (type(value) is int or isinstance(value, Decimal) and value.is_finite()):
        return value
    raise InvalidBatch("Expected a finite reported number or null.")


def content_values(row):
    author = row.get("author_id")
    day, instant = temporal(row.get("published_at"))
    return {
        "url": identifier(row["url"]), "title": row.get("title"), "content_type": row.get("content_type"),
        "author_external_id": identifier(author) if author is not None else None,
        "published_on": day, "published_at": instant,
    }


def import_content(writer, metadata, videos):
    authors = set()
    sources = {}
    for platform, external_id in sorted(videos):
        row = metadata[platform, external_id]
        fields = content_values(row)
        author = fields["author_external_id"]
        if author is not None and (platform, author) not in authors:
            writer.upsert("content_authors", {"platform_id": platform, "external_id": author},
                          {"name": row.get("author")})
            authors.add((platform, author))
        sources[platform, external_id] = writer.upsert(
            "source_content", {"platform_id": platform, "external_id": external_id},
            fields, returning="id",
        )
    return sources


def branch_for(writer, seller_id, geography, address, *, create):
    if seller_id is None or geography is None or not address or not street_line(address)[1]:
        return None
    address_key = get_address_key({"address": address})
    if create:
        return writer.upsert(
            "seller_locations", {"seller_id": seller_id, "geography_id": geography, "address_key": address_key},
            {"address": address}, returning="id", keep_existing=True,
        )
    row = writer.db.execute("""
        SELECT id FROM seller_locations WHERE seller_id = %s AND geography_id = %s AND address_key = %s
    """, (seller_id, geography, address_key)).fetchone()
    return row["id"] if row else None


def mention_values(mention):
    dietary = mention.get("dietary_attributes")
    if dietary is not None and any(not isinstance(value, str) for value in array(dietary)):
        raise InvalidBatch("Invalid reported dietary attributes.")
    return {
        "geography_id": mention["mapped_location"]["location_id"],
        "seller_type_id": mention.get("mapped_seller_type", {}).get("seller_type_id"),
        "reported_name": mention.get("name"), "reported_type": mention.get("type"),
        "reported_address": mention.get("address"), "reported_city": mention.get("city"),
        "cuisine": mention.get("cuisine"), "price": reported_number(mention, "price"),
        "currency": mention.get("currency"), "rating": reported_number(mention, "rating"),
        "rating_scale": reported_number(mention, "rating_scale"),
        "dietary_evidence": Jsonb(dietary) if dietary is not None else None,
    }


def event_values(event):
    try:
        day, instant = temporal(event.get("date"))
    except ValueError:
        day, instant = None, None  # Preserve imprecise reported dates as text.
    return {
        "reported_name": event.get("name"), "reported_date": event.get("date"),
        "occurred_on": day, "occurred_at": instant, "reported_location": event.get("location"),
        "geography_id": event.get("mapped_location", {}).get("location_id"),
        "rating": reported_number(event, "rating"), "rating_scale": reported_number(event, "rating_scale"),
    }


def import_evidence(writer, source_id, video, links):
    food_rows = []
    for position, mention in enumerate(video["sellers"]):
        seller_id, branch, conflict, resolver = links[position]
        mention_id = writer.upsert(
            "seller_mentions", {"source_content_id": source_id, "position": position},
            {**mention_values(mention), "seller_id": seller_id, "seller_location_id": branch,
             "identity_conflict": conflict, "conflicting_resolver_id": resolver if conflict else None},
            returning="id",
        )
        writer.counts["unresolved"] += seller_id is None
        writer.counts["conflicts"] += conflict
        food_rows.extend((mention_id, food) for food in food_mappings(mention, "food_items", "mapped_food_items"))
    food_rows.extend((None, food) for food in food_mappings(
        video, "unassigned_food_items", "mapped_unassigned_food_items",
    ))
    for position, (mention_id, food) in enumerate(food_rows):
        writer.upsert(
            "food_observations", {"source_content_id": source_id, "position": position},
            {"seller_mention_id": mention_id, "reported_name": food["raw_name"],
             "food_id": food.get("food_id"), "category_id": food.get("category_id")},
        )
    writer.remove_obsolete("food_observations", source_id, len(food_rows))
    writer.remove_obsolete("seller_mentions", source_id, len(video["sellers"]))
    for position, event in enumerate(video["events"]):
        writer.upsert("content_events", {"source_content_id": source_id, "position": position}, event_values(event))
    writer.remove_obsolete("content_events", source_id, len(video["events"]))


def google_outcome(seller):
    """Prefer the provider-specific decision. Accept only namespaced legacy Google lookup shapes."""
    if "provider_results" in seller:
        row = seller["provider_results"].get(GOOGLE)
    else:
        row = seller.get("enrichment")
        if row and (row.get("provider") != GOOGLE or
                    row.get("status") == "ambiguous" and len(row.get("candidate_ids", [])) < 2):
            return None
    if row is None:
        return None
    if row.get("provider", GOOGLE) != GOOGLE or row["status"] not in STATUSES:
        raise InvalidBatch("Invalid Google lookup metadata.")
    if row["status"] in {"not_attempted", "not_configured"} or not row.get("checked_at"):
        return None
    _, instant = temporal(row["checked_at"])
    if instant is None:
        raise InvalidBatch("A provider lookup requires a timestamp with timezone.")
    confidence = row.get("confidence")
    if confidence not in (None, "high", "medium"):
        raise InvalidBatch("Invalid Google lookup confidence.")
    external_id = row["external_id"]
    candidate_ids = list(dict.fromkeys(identifier(value) for value in array(row["candidate_ids"])))
    return instant, {
        "outcome": row["status"], "confidence": confidence,
        "external_id": identifier(external_id) if external_id is not None else None, "candidate_ids": candidate_ids,
    }


def import_lookups(writer, enriched, groups, sellers, touched):
    for resolver, seller_id in sellers.items():
        if resolver not in enriched or (decision := google_outcome(enriched[resolver])) is None:
            continue
        snapshot, group = enriched[resolver], groups[resolver]
        addresses = {get_address_key({"address": value}): value for value in snapshot["addresses"]}
        addresses.pop(None, None)
        supported = {get_address_key({"address": value}) for value in group["addresses"]} - {None}
        branch = None
        if (seller_id is not None and len(supported) == 1 and addresses.keys() == supported
                and snapshot["location_id"] == group["location_id"]
                and normalize(snapshot["name"]) == normalize(group["name"])):
            branch = branch_for(writer, seller_id, group["location_id"], next(iter(addresses.values())), create=False)
        checked_at, fields = decision
        key = {"resolver_id": resolver, "provider": GOOGLE, "checked_at": checked_at}
        previous = writer.db.execute("""
            SELECT seller_location_id FROM provider_lookups
            WHERE resolver_id = %s AND provider = %s AND checked_at = %s
        """, tuple(key.values())).fetchone()
        if previous and previous["seller_location_id"]:
            touched.add(previous["seller_location_id"])
            branch = branch or previous["seller_location_id"]
        writer.upsert("provider_lookups", key, {**fields, "seller_location_id": branch})
        if branch:
            touched.add(branch)


def refresh_active_links(writer, touched):
    """Project the latest eligible Google lookup for each currently supported branch."""
    if not touched:
        return
    db = writer.db
    desired = {}
    rows = db.execute("""
        SELECT DISTINCT ON (l.seller_location_id) l.*
        FROM provider_lookups l
        WHERE l.seller_location_id = ANY(%s) AND l.provider = %s
          AND EXISTS (SELECT FROM seller_mentions m WHERE m.seller_location_id = l.seller_location_id)
        ORDER BY l.seller_location_id, l.checked_at DESC, l.resolver_id
    """, (list(touched), GOOGLE))
    for row in rows:
        if row["outcome"] == "matched" and row["confidence"] == "high" and row["external_id"]:
            desired[row["seller_location_id"]] = row
    for row in db.execute("""
        SELECT seller_location_id, external_id FROM location_provider_links
        WHERE seller_location_id = ANY(%s) AND provider = %s
    """, (list(touched), GOOGLE)).fetchall():
        branch = row["seller_location_id"]
        if branch not in desired or desired[branch]["external_id"] != row["external_id"]:
            if writer.preserve_existing:
                raise InvalidBatch("Import would remove or replace an existing active provider link. Batch rolled back.")
            db.execute("DELETE FROM location_provider_links WHERE seller_location_id = %s AND provider = %s",
                       (branch, GOOGLE))
            writer.counts["removed"] += 1
    for branch, row in desired.items():
        writer.upsert(
            "location_provider_links", {"seller_location_id": branch, "provider": GOOGLE},
            {field: row[field] for field in ("external_id", "resolver_id", "checked_at")},
        )


def apply_batch(db, batch, *, preserve_existing=False):
    metadata, videos, groups, assignments, by_resolver, enriched = batch
    writer = BatchWriter(db, preserve_existing=preserve_existing)
    import_inventories(writer)
    sources = import_content(writer, metadata, videos)
    matches, conflicts, touched = {}, set(), set()
    for key, source_id in sources.items():
        current = videos[key]["sellers"]
        prior = previous_mentions(db, source_id)
        known_resolvers = {position: assignments.get((key, position)) for position in range(len(current))}
        carried, disputed = continuity(current, prior, known_resolvers)
        matches.update({(key, pos): row for pos, row in carried.items()})
        conflicts.update((key, pos) for pos in disputed)
        touched.update(row["seller_location_id"] for row in prior if row["seller_location_id"])

    sellers = {}
    lookup_sellers = {}
    counted_sellers = set()
    for resolver, (seller_id, identity, conflict) in resolve_groups(
        db, groups, by_resolver, videos, matches, conflicts,
    ).items():
        if conflict:
            conflicts.update(by_resolver[resolver])
            writer.upsert("resolver_seller_links", {"resolver_id": resolver}, {"seller_id": None}, keep_existing=True)
            lookup_sellers[resolver] = None
            continue
        if seller_id is None:
            seller_id = db.execute(
                "INSERT INTO sellers (name, normalized_name) VALUES (%s, %s) RETURNING id",
                (groups[resolver]["name"], identity[0]),
            ).fetchone()["id"]
            writer.counts["imported"] += 1
        elif seller_id not in counted_sellers:
            writer.counts["unchanged"] += 1
        counted_sellers.add(seller_id)
        writer.upsert("resolver_seller_links", {"resolver_id": resolver}, {"seller_id": seller_id})
        sellers[resolver] = seller_id
        lookup_sellers[resolver] = seller_id

    for key, source_id in sources.items():
        links = {}
        for position, mention in enumerate(videos[key]["sellers"]):
            member = key, position
            resolver = assignments.get(member)
            conflict = member in conflicts
            seller_id = sellers.get(resolver)
            if member not in assignments and member in matches:
                seller_id = matches[member]["seller_id"]
            if conflict:
                seller_id = None
            branch = branch_for(writer, seller_id, mention["mapped_location"]["location_id"],
                                mention.get("address"), create=resolver is not None)
            if branch:
                touched.add(branch)
            links[position] = seller_id, branch, conflict, resolver
        import_evidence(writer, source_id, videos[key], links)

    import_lookups(writer, enriched, groups, lookup_sellers, touched)
    refresh_active_links(writer, touched)
    writer.counts["active"] = db.execute("SELECT count(*) AS n FROM location_provider_links").fetchone()["n"]
    return writer.counts


def import_batch(path: Path, *, preserve_existing=False):
    """Import one batch atomically; expose only safe diagnostics to the CLI."""
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise InvalidBatch("Set DATABASE_URL before importing.")
    try:
        batch = load_batch(path)
        with psycopg.connect(database_url, row_factory=dict_row) as db:
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            db.execute("SELECT pg_advisory_xact_lock(401212)")
            return apply_batch(db, batch, preserve_existing=preserve_existing)
    except InvalidBatch:
        raise
    except psycopg.Error as exc:
        code = f" (SQLSTATE {exc.sqlstate})" if exc.sqlstate else ""
        raise InvalidBatch(f"Database import failed{code}. No batch changes were committed.") from exc
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as exc:
        raise InvalidBatch("Invalid import artifacts or inventory. No batch changes were committed.") from exc
