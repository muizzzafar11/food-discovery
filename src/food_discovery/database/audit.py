"""Read-only PostgreSQL catalog, integrity and batch reconciliation audit."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations
import json
from pathlib import Path
import sys

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from food_discovery.database.import_artifacts import InvalidBatch, load_batch
from food_discovery.database.import_identity import plan_sellers
from food_discovery.database.importer import matching_mention_slot, mention_snapshot
from food_discovery.database.reconciliation import review_links
from food_discovery.mapping.inventory_mapper import normalize
from food_discovery.resolution.seller_resolver import get_address_key


def rows(db, query, params=None):
    return list(db.execute(query, params))


def verify_target(db, args):
    identity = db.execute("""
        SELECT current_database() AS database, current_user AS role,
               current_setting('port')::int AS port, version() AS version,
               current_setting('server_version_num')::int / 10000 AS major,
               current_setting('data_directory') AS data_directory
    """).fetchone()
    if args.data_directory is not None and (identity["database"], identity["role"], identity["port"],
        identity["major"], identity["data_directory"]) != (
        args.database, args.user, args.port, 17, args.data_directory
    ):
        raise InvalidBatch("Connected PostgreSQL target does not match the explicit expectations.")
    return identity


def catalog(db):
    columns = rows(db, """
        SELECT table_name, column_name, data_type, is_nullable, column_default, is_identity
        FROM information_schema.columns WHERE table_schema='public'
        ORDER BY table_name, ordinal_position
    """)
    constraints = rows(db, """
        SELECT c.relname AS relation, conname AS name, contype AS type, convalidated AS validated,
               pg_get_constraintdef(k.oid) AS definition
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        WHERE c.relnamespace='public'::regnamespace ORDER BY relation, name
    """)
    indexes = rows(db, """
        SELECT t.relname AS relation, i.relname AS name, x.indisvalid AS valid,
               pg_get_indexdef(i.oid) AS definition
        FROM pg_index x JOIN pg_class t ON t.oid=x.indrelid JOIN pg_class i ON i.oid=x.indexrelid
        WHERE t.relnamespace='public'::regnamespace ORDER BY relation, name
    """)
    views = rows(db, "SELECT viewname, definition FROM pg_views WHERE schemaname='public' ORDER BY viewname")
    counts = {}
    for table in rows(db, "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"):
        name = table["tablename"]
        counts[name] = db.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(
            sql.Identifier("public", name)
        )).fetchone()["n"]
    return dict(columns=columns, constraints=constraints, indexes=indexes, views=views, table_counts=counts)


def orphan_checks(db):
    """Check every installed public FK, including composite and unvalidated keys."""
    definitions = rows(db, """
        SELECT k.conname, s.relname AS child, n.nspname AS parent_schema,
               p.relname AS parent, k.confmatchtype AS match_type,
               array_agg(a.attname ORDER BY u.ord) AS source_columns,
               array_agg(b.attname ORDER BY u.ord) AS target_columns
        FROM pg_constraint k JOIN pg_class s ON s.oid=k.conrelid
        JOIN pg_class p ON p.oid=k.confrelid JOIN pg_namespace n ON n.oid=p.relnamespace
        CROSS JOIN LATERAL unnest(k.conkey,k.confkey) WITH ORDINALITY u(src,dst,ord)
        JOIN pg_attribute a ON (a.attrelid,a.attnum)=(s.oid,u.src)
        JOIN pg_attribute b ON (b.attrelid,b.attnum)=(p.oid,u.dst)
        WHERE k.contype='f' AND s.relnamespace='public'::regnamespace
        GROUP BY k.oid,s.relname,n.nspname,p.relname ORDER BY child,k.conname
    """)
    for fk in definitions:
        source = [sql.Identifier("s", name) for name in fk["source_columns"]]
        target = [sql.Identifier("p", name) for name in fk["target_columns"]]
        nonnull = sql.SQL(" OR " if fk["match_type"] == "f" else " AND ").join(
            sql.SQL("{} IS NOT NULL").format(column) for column in source
        )
        equality = sql.SQL(" AND ").join(sql.SQL("{} = {}").format(a, b) for a, b in zip(source, target))
        query = sql.SQL("""
            SELECT count(*) AS n FROM {} s WHERE ({})
              AND NOT EXISTS (SELECT FROM {} p WHERE {})
        """).format(sql.Identifier("public", fk["child"]), nonnull,
                    sql.Identifier(fk["parent_schema"], fk["parent"]), equality)
        if count := db.execute(query).fetchone()["n"]:
            yield finding("CRITICAL", fk["conname"], count, "Investigate orphaned foreign-key references.")


def finding(severity, code, affected, action):
    return dict(severity=severity, code=code, affected=affected, action=action)


def integrity(db, schema, check):
    findings = []
    if check in ("all", "status"):
        findings.extend(orphan_checks(db))
        findings.extend(finding("HIGH", "unvalidated_constraint", [c["relation"], c["name"]],
                                "Review and validate the constraint.") for c in schema["constraints"]
                        if not c["validated"])
        findings.extend(finding("MEDIUM", "invalid_index", [i["relation"], i["name"]],
                                "Inspect index validity before relying on it.") for i in schema["indexes"]
                        if not i["valid"])
    checks = [
        ("mentions", "HIGH", "mention_location_scope", "seller_mentions", """
            SELECT m.id FROM seller_mentions m JOIN seller_locations b ON b.id=m.seller_location_id
            WHERE (m.seller_id,m.geography_id) IS DISTINCT FROM (b.seller_id,b.geography_id)
        """, "Review branch and geography assignments."),
        ("mentions", "MEDIUM", "identity_conflict", "seller_mentions", """
            SELECT id, conflicting_resolver_id FROM seller_mentions WHERE identity_conflict
        """, "Review resolver and source evidence."),
        ("sellers", "LOW", "unmapped_resolver", "resolver_seller_links", """
            SELECT resolver_id FROM resolver_seller_links WHERE seller_id IS NULL
        """, "Review unresolved resolver links."),
        ("mentions", "INFORMATIONAL", "unresolved_mention", "seller_mentions", """
            SELECT id FROM seller_mentions WHERE seller_id IS NULL
        """, "Leave unresolved unless source evidence supports a seller."),
        ("sellers", "HIGH", "provider_link_evidence_mismatch", "location_provider_links", """
            SELECT l.seller_location_id, l.provider FROM location_provider_links l
            JOIN provider_lookups p USING (resolver_id,provider,checked_at)
            JOIN seller_locations b ON b.id=l.seller_location_id
            JOIN resolver_seller_links r ON r.resolver_id=l.resolver_id
            WHERE (p.external_id,p.seller_location_id,r.seller_id,p.outcome,p.confidence)
                IS DISTINCT FROM (l.external_id,l.seller_location_id,b.seller_id,'matched','high')
        """, "Verify the lookup, branch and resolver supporting the active association."),
        ("food", "HIGH", "food_category_mismatch", "food_observations", """
            SELECT f.source_content_id,f.position FROM food_observations f JOIN food_items i ON i.id=f.food_id
            WHERE f.category_id IS DISTINCT FROM i.category_id
        """, "Check the inventory category supplied by the source mapping."),
        ("food", "HIGH", "invalid_dish_rating", "food_ratings", """
            SELECT observation_id,claim_key FROM food_ratings
            WHERE score::text IN ('NaN','Infinity','-Infinity') OR score<0
               OR scale::text IN ('NaN','Infinity','-Infinity') OR scale<=0 OR score>scale
        """, "Review the score and reported scale."),
        ("food", "LOW", "unknown_dish_rating_scale", "food_ratings", """
            SELECT observation_id,claim_key FROM food_ratings WHERE scale IS NULL
        """, "Keep the unknown scale and exclude it from normalized scores."),
        ("food", "MEDIUM", "seller_rating_review", "seller_mentions", """
            SELECT id FROM seller_mentions WHERE rating<0 OR rating_scale<=0 OR rating>rating_scale
             OR rating::text IN ('NaN','Infinity','-Infinity')
             OR rating_scale::text IN ('NaN','Infinity','-Infinity')
        """, "Review the extraction and scale."),
        ("food", "HIGH", "invalid_dish_price", "food_prices", """
            SELECT observation_id,claim_key FROM food_prices
            WHERE amount::text IN ('NaN','Infinity','-Infinity') OR amount<0
               OR (kind='discount_percent' AND (amount>100 OR currency IS NOT NULL))
        """, "Validate the amount, kind and reported currency."),
        ("food", "MEDIUM", "claim_evidence_review", "food_claims", """
            SELECT observation_id,claim_key,kind FROM food_claims
            WHERE evidence='[]'::jsonb OR trim(statement)='' OR kind='certification'
        """, "Verify attribution, scope and certification against the original source."),
    ]
    if "active_food_observations" in {v["viewname"] for v in schema["views"]}:
        checks.append(("food", "MEDIUM", "identical_active_food_evidence", "food_observations", """
            SELECT source_content_id,seller_mention_id,observation_hash,
                   array_agg(observation_id ORDER BY observation_id) AS observations
            FROM active_food_observations WHERE observation_hash IS NOT NULL
            GROUP BY source_content_id,seller_mention_id,observation_hash HAVING count(*)>1
        """, "Compare source evidence and serving context before treating observations as duplicates."))
    checks.extend([
        ("food", "MEDIUM", "missing_food_evidence", "food_ratings", """
            SELECT observation_id,claim_key FROM food_ratings WHERE evidence='[]'::jsonb
        """, "Review attribution and the source of the rating."),
        ("food", "MEDIUM", "promo_price_review", "food_prices", """
            SELECT p.observation_id,p.claim_key,q.claim_key AS regular_claim
            FROM food_prices p JOIN food_prices q USING (observation_id)
            WHERE p.kind='sale' AND q.kind='regular' AND p.currency=q.currency
              AND (p.quantity,p.unit) IS NOT DISTINCT FROM (q.quantity,q.unit)
              AND p.amount>q.amount
        """, "Verify that the reported prices compare the same offer and currency."),
    ])
    if "amount_basis" in {c["column_name"] for c in schema["columns"]}:
        checks.append(("food", "HIGH", "currency_inference_mismatch", "food_prices", """
            SELECT observation_id,claim_key FROM food_prices
            WHERE (inferred_currency IS NULL) <> (currency_basis IS NULL)
               OR (inferred_currency IS NOT NULL AND (currency IS NOT NULL OR trim(currency_basis)=''))
        """, "Review currency inference and its justification."))
    for group, severity, code, table, query, action in checks:
        if check in ("all", group) and table in schema["table_counts"]:
            if affected := rows(db, query):
                findings.append(finding(severity, code, affected, action))
    return findings


def lineage(db):
    entries = rows(db, """
        SELECT f.observation_id, f.source_content_id, f.seller_mention_id, f.reported_name,
               f.retired_at, f.reconciliation, s.platform_id, s.external_id
        FROM food_observations f JOIN source_content s ON s.id=f.source_content_id
        ORDER BY f.observation_id
    """)
    by_id = {row["observation_id"]: row for row in entries}
    expected = {"preserve": (False, 0, 0), "reject": (False, 0, 0), "equivalent": (False, 1, 1),
                "retire": (True, 0, 0), "refine": (True, 1, 1), "split": (True, 2, None),
                "merge": (True, 1, 1)}
    edges = {}
    findings = []
    for row in entries:
        oid = row["observation_id"]
        audit = row["reconciliation"]
        retired = row["retired_at"] is not None
        if audit is None and not retired:
            continue
        valid = isinstance(audit, dict)
        if valid:
            operation = audit.get("operation")
            state, minimum, maximum = expected.get(operation, (None, 0, 0))
            targets = audit.get("replacement_observation_ids", [])
            valid = (state == retired and isinstance(targets, list)
                     and all(type(t) is int for t in targets)
                     and len(set(targets)) == len(targets)
                     and minimum <= len(targets) <= (maximum if maximum is not None else len(targets))
                     and (audit.get("observation_id"), audit.get("platform"), audit.get("source_id"))
                     == (oid, row["platform_id"], row["external_id"])
                     and all(isinstance(audit.get(k), str) and audit[k].strip()
                             for k in ("existing_fingerprint", "source_fingerprint", "reason")))
            if valid:
                valid = all(t in by_id and by_id[t]["source_content_id"] == row["source_content_id"]
                            for t in targets)
                valid = valid and (targets == [oid] if operation == "equivalent" else oid not in targets)
            if valid and retired:
                edges[oid] = targets
        if not valid:
            findings.append(finding("HIGH", "invalid_food_lineage", oid, "Review reconciliation audit and lineage."))
    # Kahn's algorithm detects cycles without recursion on long histories.
    incoming = Counter(target for targets in edges.values() for target in targets if target in edges)
    ready = [oid for oid in edges if not incoming[oid]]
    while ready:
        for target in edges[ready.pop()]:
            incoming[target] -= 1
            if target in edges and incoming[target] == 0:
                ready.append(target)
    blocked = sorted(oid for oid in edges if incoming[oid] > 0)
    if blocked:
        findings.append(finding("CRITICAL", "food_lineage_cycle", blocked, "Inspect cycles and dependent lineage."))
    return dict(active=sum(row["retired_at"] is None for row in entries),
                historical=sum(row["retired_at"] is not None for row in entries),
                decisions=[row for row in entries if row["reconciliation"] is not None]), findings


def projection(db, batch, mentions, structured):
    _, videos, groups, assignments, by_resolver, _, _ = batch
    source_rows = rows(db, "SELECT id,platform_id,external_id FROM source_content")
    source_ids = {(row["platform_id"], row["external_id"]): row["id"] for row in source_rows}
    carried, conflicts, _, planned = plan_sellers(
        db, {key: source_ids.get(key) for key in videos}, videos, groups, assignments, by_resolver,
    )
    targets = review_links(db, videos, assignments, carried, conflicts, planned)
    stored = defaultdict(dict)
    for row in mentions:
        stored[row["source_content_id"]][row["position"]] = row
    projected = []
    matched = {}
    for key, video in sorted(videos.items()):
        prior = stored[source_ids.get(key)]
        used = set()
        for position, mention in enumerate(video["sellers"]):
            member = key, position
            seller, branch, conflict = targets[member]
            resolver = assignments.get(member)
            fields = mention_snapshot(mention, seller, branch, conflict, resolver, structured=structured)
            slot = matching_mention_slot(prior, used, fields)
            alternative_ids = [
                row["id"] for row in prior.values()
                if normalize(row["reported_name"] or "") == normalize(mention.get("name") or "")
            ]
            entry = dict(platform=key[0], source_id=key[1], artifact_position=position,
                         resolver_id=resolver, expected=fields, same_name_stored_mentions=alternative_ids,
                         stored_mention_id=None)
            if slot is not None:
                used.add(slot)
                entry["stored_mention_id"] = prior[slot]["id"]
                matched[prior[slot]["id"]] = entry
            projected.append(entry)
    by_mention = defaultdict(list)
    for candidate in projected:
        for mention_id in candidate["same_name_stored_mentions"]:
            by_mention[mention_id].append(candidate)
    included = {source_ids.get(key) for key in videos}
    for row in mentions:
        entry = matched.get(row["id"])
        if entry:
            state = "matches_current_batch_facts"
        elif row["source_content_id"] in included:
            state = "retained_outside_current_batch_projection"
        else:
            state = "source_outside_batch"
        alternatives = []
        if entry is None:
            for candidate in by_mention.get(row["id"], ()):
                changed = sorted(key for key, value in candidate["expected"].items() if row[key] != value)
                alternatives.append(dict(
                    artifact_position=candidate["artifact_position"],
                    stored_mention_id=candidate["stored_mention_id"],
                    resolver_id=candidate["resolver_id"], changed_fields=changed,
                ))
        row.update(batch_comparison=state, batch_mention=entry, same_name_batch_alternatives=alternatives)
    return dict(mentions=projected, resolved_groups=[dict(
        resolver_id=rid, name=groups[rid]["name"], seller_id=target[0], conflict=target[2],
        sources=sorted({key for key, _ in by_resolver[rid]})
    ) for rid, target in sorted(planned.items())])


def duplicate_candidates(sellers, parents=None):
    from food_discovery.matching.geography import geographic_relation
    branches = {seller["id"]: seller["locations"] for seller in sellers}
    parents = parents or {}
    signatures = defaultdict(list)
    for seller in sellers:
        sid = seller["id"]
        name = "".join(character for character in normalize(seller["name"]) if character.isalnum())
        if name:
            signatures[("normalized_name", name)].append(sid)
        for branch in seller["locations"]:
            address = get_address_key(branch) or branch["address_key"]
            if address:
                signatures[("shared_address", address)].append(sid)
    candidates = []
    for evidence, ids in sorted(signatures.items()):
        ids = sorted(set(ids))
        if len(ids) > 1:
            comparisons = [
                dict(left=left.get("id"), right=right.get("id"),
                     geography=geographic_relation(left["geography_id"], right["geography_id"], parents),
                     same_address=bool(left["address_key"] and left["address_key"] == right["address_key"]),
                     shared_providers=sorted(set(left.get("providers", [])) & set(right.get("providers", []))))
                for a, b in combinations(ids, 2) for left in branches[a] for right in branches[b]
            ]
            candidates.append(dict(evidence=evidence, seller_ids=ids, severity="MEDIUM",
                                   branch_comparisons=comparisons,
                                   action="Compare addresses, geography and source evidence before suggesting a merge."))
    return candidates


def seller_report(db, mentions, batch_projection):
    sellers = rows(db, "SELECT * FROM sellers ORDER BY normalized_name,id")
    branches = defaultdict(list)
    for row in rows(db, """
        SELECT b.*, ARRAY(SELECT provider || ':' || external_id FROM location_provider_links p
                          WHERE p.seller_location_id=b.id ORDER BY provider,external_id) AS providers
        FROM seller_locations b ORDER BY b.id
    """):
        branches[row["seller_id"]].append(row)
    resolvers = defaultdict(list)
    for row in rows(db, "SELECT * FROM resolver_seller_links ORDER BY resolver_id"):
        resolvers[row["seller_id"]].append(row["resolver_id"])
    by_seller = defaultdict(list)
    for row in mentions:
        by_seller[row["seller_id"]].append(row)
    group_ids = defaultdict(list)
    for group in batch_projection.get("resolved_groups", []):
        if not group["conflict"]:
            group_ids[group["seller_id"]].append(group["resolver_id"])
    for seller in sellers:
        sid = seller["id"]
        related = by_seller[sid]
        seller.update(resolver_ids=resolvers[sid], batch_resolver_ids=group_ids[sid], locations=branches[sid],
                      mention_ids=[m["id"] for m in related],
                      source_ids=sorted({(m["platform_id"], m["external_id"]) for m in related}),
                      comparison_counts=dict(Counter(m.get("batch_comparison", "batch_unavailable") for m in related)),
                      membership_counts=dict(Counter(str(m.get("is_current")) for m in related)),
                      food_observation_count=sum(m["food_observation_count"] for m in related),
                      location_count=len(branches[sid]),
                      provider_association_count=sum(len(b["providers"]) for b in branches[sid]))
        if batch_projection and not group_ids[sid]:
            seller.update(severity="INFORMATIONAL", explanation="No group in this batch plans to use this seller.",
                          action="Retain the identity and inspect its saved evidence.")
    parents = {row["id"]: row["parent_id"] for row in rows(db, "SELECT id,parent_id FROM geographies")}
    return sellers, duplicate_candidates(sellers, parents)


def run(db, args):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    db.execute("SET LOCAL search_path = public, pg_catalog")
    identity = verify_target(db, args)
    schema = catalog(db)
    tables = schema["table_counts"]
    views = {view["viewname"] for view in schema["views"]}
    structured = "food_ratings" in tables
    history = "active_food_observations" in views
    result = dict(identity=identity, catalog=schema, capabilities=dict(
        core="source_content" in tables, creators={"creators", "creator_profiles"} <= tables.keys(),
        structured_food=structured, food_history=history,
        current_mentions="current_seller_mentions" in views,
    ))
    findings = result["findings"] = integrity(db, schema, args.check)
    if "seller_mentions" in tables and args.check in ("all", "sellers", "mentions"):
        mentions = rows(db, """
            SELECT m.*, s.platform_id,s.external_id,
                   (SELECT count(*) FROM food_observations f WHERE f.seller_mention_id=m.id) AS food_observation_count
            FROM seller_mentions m JOIN source_content s ON s.id=m.source_content_id ORDER BY m.id
        """)
        result["mentions"] = mentions
        result["mention_membership"] = dict(Counter(str(m.get("is_current")) for m in mentions))
        batch_projection = projection(db, load_batch(args.batch), mentions, structured) if args.batch else {}
        result["batch_projection"] = batch_projection
        if batch_projection:
            result["mention_batch_comparison"] = dict(Counter(m["batch_comparison"] for m in mentions))
        result["sellers"], candidates = seller_report(db, mentions, batch_projection)
        result["duplicate_candidates"] = candidates
        if candidates:
            findings.append(finding("MEDIUM", "duplicate_candidates", len(candidates), "Review locally stored evidence."))
    if history and args.check in ("all", "food", "reconciliation"):
        result["food_history"], detail = lineage(db)
        findings.extend(detail)
    return result


def add_arguments(parser, *, explicit=False, status=False):
    parser.add_argument("--host", required=explicit)
    parser.add_argument("--port", type=int, required=explicit)
    parser.add_argument("--user", required=explicit)
    parser.add_argument("--database", required=explicit)
    parser.add_argument("--data-directory", required=explicit)
    if status:
        parser.set_defaults(check="status")
    else:
        parser.add_argument("--check", choices=("all", "status", "mentions", "sellers", "food", "reconciliation"),
                            default="all")
    parser.add_argument("--batch", type=Path)
    parser.add_argument("--json", action="store_true")


def configured_report(args):
    from dotenv import load_dotenv
    import os

    explicit = (args.host, args.port, args.user, args.database, args.data_directory)
    if any(value is not None for value in explicit):
        if not all(value is not None for value in explicit):
            raise InvalidBatch("Explicit audit requires host, port, user, database and data directory.")
        dsn = psycopg.conninfo.make_conninfo(host=args.host, port=args.port, user=args.user,
                                            dbname=args.database)
    else:
        load_dotenv()
        dsn = os.environ.get("DATABASE_URL")
        if not dsn:
            raise InvalidBatch("Configure DATABASE_URL or provide the explicit audit target.")
    with psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row) as db:
        return run(db, args)


def execute(args):
    try:
        report = configured_report(args)
    except InvalidBatch as exc:
        print(exc, file=sys.stderr)
        return 2
    except (OSError, psycopg.Error) as exc:
        code = getattr(exc, "sqlstate", None) or type(exc).__name__
        print(f"Audit could not complete ({code}).", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, default=str, indent=2))
    else:
        print("PostgreSQL", report["identity"])
        print("Capabilities", report["capabilities"])
        print("Tables", report["catalog"]["table_counts"])
        print("Constraints", len(report["catalog"]["constraints"]))
        for key in ("mention_membership", "mention_batch_comparison"):
            if key in report:
                print(key, report[key])
        if history := report.get("food_history"):
            print(f"Food observations: {history['active']} active, {history['historical']} historical")
        for item in report["findings"]:
            affected = item["affected"]
            if isinstance(affected, list):
                affected = f"{len(affected)} entries"
            print(f"{item['severity']} {item['code']} ({affected}). {item['action']}")
        print("Semantic claims, reviewer attribution and possible duplicates require source review.")
    return int(any(item["severity"] in ("CRITICAL", "HIGH") for item in report["findings"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser, explicit=True)
    return execute(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
