"""Transactional PostgreSQL import of explicitly selected, eligible JSON artifacts."""
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
import os
from pathlib import Path

from food_discovery.database.import_artifacts import InvalidBatch, array, food_mappings, identifier, load_batch
from food_discovery.database.import_identity import plan_sellers, target_seller
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.enrichment.associations import STATUSES
from food_discovery.enrichment.candidate_mapper import street_line
from food_discovery.mapping.inventory_mapper import normalize
from food_discovery.resolution.seller_resolver import get_address_key

GOOGLE = "google_places"


class BatchWriter:
    """Count changed and unchanged rows while applying explicit, field-level upserts."""

    def __init__(self, db, *, preserve_existing=False, decisions=None):
        self.db = db
        self.preserve_existing = preserve_existing or decisions is not None
        self.decisions = dict(decisions or {})
        self.reviewing = decisions is not None
        self.history = db.execute(
            "SELECT to_regclass('active_food_observations') IS NOT NULL AS present"
        ).fetchone()["present"]
        self.tracks_current_mentions = db.execute(
            "SELECT to_regclass('current_seller_mentions') IS NOT NULL AS present"
        ).fetchone()["present"]
        self.preserve_existing |= self.history
        self.counts = Counter()

    def upsert(self, table, key, fields, *, returning=None, keep_existing=False):
        from psycopg import sql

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
        from psycopg import sql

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
    writer.food_inventory = inventories["master_food_inventory.json"]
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
        if writer.preserve_existing:
            existing = writer.db.execute(
                """SELECT * FROM source_content WHERE platform_id = %s AND external_id = %s""",
                (platform, external_id),
            ).fetchone()
            if existing and (prior_author := existing["author_external_id"]) is not None:
                if author is not None and author != prior_author:
                    raise InvalidBatch(f"Content author identity conflict for {platform} {external_id}. Batch rolled back.")
                fields["author_external_id"] = prior_author
            if existing:
                fields = {field: existing[field] if value is None else value for field, value in fields.items()}
        if author is not None and (platform, author) not in authors:
            writer.upsert("content_authors", {"platform_id": platform, "external_id": author},
                          {"name": row.get("author")},
                          keep_existing=writer.preserve_existing and row.get("author") is None)
            authors.add((platform, author))
        sources[platform, external_id] = writer.upsert(
            "source_content", {"platform_id": platform, "external_id": external_id},
            fields, returning="id",
        )
    return sources


def import_verified_creators(writer, creators):
    for creator in creators:
        creator_id = creator["id"]
        writer.upsert("creators", {"id": creator_id},
                      {"display_name": creator["display_name"], "classification": creator.get("classification")})
        for profile in creator["profiles"]:
            source, author_id = profile["source"], profile["author_id"]
            key = {"platform_id": source, "external_id": author_id}
            current = writer.db.execute(
                """SELECT creator_id FROM creator_profiles
                   WHERE platform_id = %s AND external_id = %s""", (source, author_id),
            ).fetchone()
            if current and current["creator_id"] != creator_id:
                raise InvalidBatch(f"Creator identity conflict for {source} {author_id}. Batch rolled back.")
            present = writer.db.execute(
                """SELECT 1 FROM content_authors WHERE platform_id = %s AND external_id = %s""",
                (source, author_id),
            ).fetchone()
            if not present:
                writer.counts["missing_creator_profiles"] += 1
                continue
            writer.upsert("creator_profiles", key, {"creator_id": creator_id}, keep_existing=True)


def existing_branch(db, seller_id, geography, address_key):
    row = db.execute("""
        SELECT id FROM seller_locations WHERE seller_id = %s AND geography_id = %s AND address_key = %s
    """, (seller_id, geography, address_key)).fetchone()
    return row["id"] if row else None


def branch_for(writer, seller_id, geography, address, *, create):
    if seller_id is None or geography is None or not address or not street_line(address)[1]:
        return None
    address_key = get_address_key({"address": address})
    if create:
        return writer.upsert(
            "seller_locations", {"seller_id": seller_id, "geography_id": geography, "address_key": address_key},
            {"address": address}, returning="id", keep_existing=True,
        )
    return existing_branch(writer.db, seller_id, geography, address_key)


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
        "dietary_evidence": dietary,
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


def mention_snapshot(mention, seller_id, branch, conflict, resolver, *, structured):
    from food_discovery.database.food_evidence import json_evidence

    fields = mention_values(mention)
    if structured:
        fields.update(business_handles=mention.get("business_handles", []),
                      claims=json_evidence(mention.get("claims", [])))
    return dict(fields, seller_id=seller_id, seller_location_id=branch, identity_conflict=conflict,
                conflicting_resolver_id=resolver if conflict else None)


def matching_mention_slot(prior, used, fields):
    """Reuse identical facts independently of the incoming extraction order."""
    return min(
        (slot for slot, row in prior.items() if slot not in used
         and all(row[key] == value for key, value in fields.items())),
        key=lambda slot: (prior[slot].get("is_current") is not True, slot),
        default=None,
    )


def import_evidence(writer, source_id, key, video, links, assignments, review_targets):
    from psycopg.types.json import Jsonb

    from food_discovery.database.food_evidence import prior_foods, store_foods, protect_seller_evidence
    migrated = writer.db.execute("SELECT to_regclass('food_ratings') AS t").fetchone()["t"] is not None
    version = video.get("schema_version", 1)
    if version == 2 and not migrated:
        raise InvalidBatch("Apply migrations/003_food_evidence.sql before structured import.")
    history = writer.history
    if writer.reviewing and not history:
        raise InvalidBatch("Apply migration 004 before using reconciliation decisions.")
    if migrated and not history:
        protect_seller_evidence(writer,source_id,video["sellers"])
    previous = prior_foods(writer.db, source_id, history=history) if migrated else []
    food_rows = []
    prior_mentions = {}
    if history:
        prior_mentions = {row["position"]: row for row in writer.db.execute(
            "SELECT * FROM seller_mentions WHERE source_content_id=%s", (source_id,)
        )}
    next_mention = max(prior_mentions, default=-1) + 1
    used_mentions = set()
    for position, mention in enumerate(video["sellers"]):
        seller_id, branch, conflict, resolver = links[position]
        fields = mention_snapshot(mention, seller_id, branch, conflict, resolver, structured=migrated)
        if history:
            slot = matching_mention_slot(prior_mentions, used_mentions, fields)
            if slot is None:
                slot = next_mention
                next_mention += 1
            position = slot
            used_mentions.add(position)
        if writer.tracks_current_mentions:
            fields["is_current"] = True
        for field in ("dietary_evidence", "claims"):
            if fields.get(field) is not None:
                fields[field] = Jsonb(fields[field])
        mention_id = writer.upsert("seller_mentions", {"source_content_id": source_id, "position": position},
                                   fields, returning="id")
        writer.counts["unresolved"] += seller_id is None
        writer.counts["conflicts"] += conflict
        food_rows.extend((mention_id, mention, food) for food in food_mappings(mention, "food_items", "mapped_food_items"))
    if writer.tracks_current_mentions:
        changed = writer.db.execute("""
            UPDATE seller_mentions SET is_current = FALSE
            WHERE source_content_id = %s AND NOT (position = ANY(%s))
              AND is_current IS DISTINCT FROM FALSE
        """, (source_id, sorted(used_mentions)))
        writer.counts["imported"] += changed.rowcount
    food_rows.extend((None, {}, food) for food in food_mappings(
        video, "unassigned_food_items", "mapped_unassigned_food_items",
    ))
    if history:
        from food_discovery.database.reconciliation import incoming_rows, reconcile

        reconcile(writer, source_id, key, food_rows, list(incoming_rows(video, key, assignments, review_targets)), previous, version)
    elif migrated:
        store_foods(writer, source_id, food_rows, previous, version)
    else:
        for position, (mention_id, _, food) in enumerate(food_rows):
            writer.upsert(
                "food_observations", {"source_content_id": source_id, "position": position},
                {"seller_mention_id": mention_id, "reported_name": food["raw_name"],
                 "food_id": food.get("food_id"), "category_id": food.get("category_id")},
            )
        writer.remove_obsolete("food_observations", source_id, len(food_rows))
    if not history:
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
            SELECT * FROM provider_lookups
            WHERE resolver_id = %s AND provider = %s AND checked_at = %s
        """, tuple(key.values())).fetchone()
        if previous and writer.history and any(previous[k] != v for k, v in fields.items()):
            raise InvalidBatch("Import conflicts with saved provider evidence for the same lookup timestamp.")
        if previous and previous["seller_location_id"]:
            if writer.history and branch and branch != previous["seller_location_id"]:
                raise InvalidBatch("Import would move a saved provider lookup to a different branch.")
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


def apply_batch(db, batch, *, preserve_existing=False, decisions=None):
    from psycopg.types.json import Jsonb

    metadata, videos, groups, assignments, by_resolver, enriched, creators = batch
    if creators:
        schema = db.execute("""
            SELECT to_regclass('creators') IS NOT NULL AND to_regclass('creator_profiles') IS NOT NULL AS ready
        """).fetchone()
        if not schema["ready"]:
            raise InvalidBatch("Apply migrations/002_creator_identity.sql to the target database before importing "
                               "verified creators. No batch changes were committed.")
    writer = BatchWriter(db, preserve_existing=preserve_existing, decisions=decisions)
    import_inventories(writer)
    sources = import_content(writer, metadata, videos)
    for key, source_id in sources.items():
        if writer.history:
            from food_discovery.database.reconciliation import fingerprint
            from food_discovery.preprocessing.account_mentions import candidate_accounts

            for candidate in candidate_accounts(key[0], metadata[key]):
                writer.upsert("source_account_mentions",
                              {"source_content_id": source_id, "evidence_hash": fingerprint(candidate)},
                              {"evidence": Jsonb(candidate)})
        if group := metadata[key].get("verified_review_group"):
            prior = db.execute("SELECT group_id FROM review_group_members WHERE source_content_id=%s",(source_id,)).fetchone()
            if prior and prior["group_id"] != group:
                raise InvalidBatch("Conflicting verified review group membership")
            writer.upsert("review_group_members", {"source_content_id":source_id},
                          {"group_id":group,"evidence":metadata[key]["review_verification"]})
    if creators:
        import_verified_creators(writer, creators)
    matches, conflicts, touched, planned = plan_sellers(db, sources, videos, groups, assignments, by_resolver)
    review_targets = {}
    if writer.history:
        from food_discovery.database.reconciliation import review_links

        review_targets = review_links(db, videos, assignments, matches, conflicts, planned)
    sellers = {}
    lookup_sellers = {}
    counted_sellers = set()
    for resolver, (seller_id, identity, conflict) in planned.items():
        if conflict:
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
            seller_id = target_seller(member, assignments, matches, conflicts, sellers)
            branch = branch_for(writer, seller_id, mention["mapped_location"]["location_id"],
                                mention.get("address"), create=resolver is not None)
            if branch:
                touched.add(branch)
            links[position] = seller_id, branch, conflict, resolver
        import_evidence(writer, source_id, key, videos[key], links, assignments, review_targets)

    if writer.decisions:
        raise InvalidBatch("Reconciliation file contains unused decisions. Batch rolled back.")
    import_lookups(writer, enriched, groups, lookup_sellers, touched)
    refresh_active_links(writer, touched)
    writer.counts["active"] = db.execute("SELECT count(*) AS n FROM location_provider_links").fetchone()["n"]
    return writer.counts


def import_batch(path: Path, *, preserve_existing=False, decisions=None, reconcile_food=False):
    """Import one batch atomically; expose only safe diagnostics to the CLI."""
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise InvalidBatch("Set DATABASE_URL before importing.")
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise InvalidBatch("PostgreSQL import requires a working psycopg installation and libpq. See docs/postgresql_import.md.") from exc
    try:
        if reconcile_food:
            raise InvalidBatch("Unreviewed reconciliation is disabled. Supply a decisions file.")
        batch = load_batch(path)
        with psycopg.connect(database_url, row_factory=dict_row) as db:
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            db.execute("SELECT pg_advisory_xact_lock(401212)")
            return apply_batch(db, batch, preserve_existing=preserve_existing, decisions=decisions)
    except InvalidBatch:
        raise
    except psycopg.Error as exc:
        code = f" (SQLSTATE {exc.sqlstate})" if exc.sqlstate else ""
        raise InvalidBatch(f"Database import failed{code}. No batch changes were committed.") from exc
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as exc:
        raise InvalidBatch("Invalid import artifacts or inventory. No batch changes were committed.") from exc
