"""Plan source-local dish continuity and bind operator decisions to reviewed evidence."""

from collections import Counter
import hashlib
import json
import os

import psycopg
from psycopg.rows import dict_row

from food_discovery.database.food_evidence import canonical, observation_signature, prior_foods
from food_discovery.database.import_artifacts import InvalidBatch, food_mappings, load_batch
from food_discovery.matching.normalization import normalize_text


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def term(value):
    return normalize_text(value.replace("’", "").replace("'", "")) if value else value


def review_links(db, videos, assignments, matches, conflicts, planned):
    """Capture durable seller and branch targets without reserving new identities."""
    from food_discovery.database.import_identity import target_seller
    from food_discovery.database.importer import existing_branch
    from food_discovery.enrichment.candidate_mapper import street_line
    from food_discovery.resolution.seller_resolver import get_address_key

    sellers = {resolver: seller_id or "new_seller" for resolver, (seller_id, _, conflict) in planned.items()
               if not conflict}
    links = {}
    for key, video in videos.items():
        for position, mention in enumerate(video["sellers"]):
            member = key, position
            seller = target_seller(member, assignments, matches, conflicts, sellers)
            geography = mention["mapped_location"]["location_id"]
            address = mention.get("address")
            branch = None
            if seller and geography and address and street_line(address)[1]:
                if seller != "new_seller":
                    branch = existing_branch(db, seller, geography, get_address_key({"address": address}))
                if branch is None and assignments.get(member):
                    branch = "new_branch"
            links[member] = seller, branch, member in conflicts
    return links


def incoming_rows(video, key, assignments, links):
    for position, seller in enumerate(video["sellers"]):
        member = key, position
        seller = dict(seller, resolver_id=assignments.get(member), resolution_supplied=member in assignments,
                      review_link=links[member])
        for food in food_mappings(seller, "food_items", "mapped_food_items"):
            yield True, seller, food
    for food in food_mappings(video, "unassigned_food_items", "mapped_unassigned_food_items"):
        yield False, {}, food


def association_compatible(old, entry):
    from food_discovery.database.food_evidence import json_evidence
    from food_discovery.database.importer import mention_values

    assigned, seller, _ = entry
    if not assigned:
        return old["seller_mention_id"] is None
    seller_id, branch, conflict = seller["review_link"]
    if old["seller_mention_id"] is None or conflict:
        return False
    if (seller_id, branch) != (old["seller_id"], old["seller_location_id"]):
        return False
    if seller_id:
        return True
    existing = old["seller_evidence"]
    fields = dict(mention_values(seller), business_handles=seller.get("business_handles", []),
                  claims=json_evidence(seller.get("claims", [])))
    # An unresolved mention has no durable seller UUID. Require identical reported facts.
    return all(existing[k] == json_evidence(v) for k, v in fields.items())


def plan(key, previous, rows, inventory=None):
    """Return old-row proposals and candidate indexes without changing the database."""
    def proposed(entry):
        assigned, seller, food = entry
        return assigned, seller.get("name"), seller.get("address"), seller.get("city"), food["raw_name"]

    def stored(row):
        return row["seller_mention_id"] is not None, row["seller_name"], row["address"], row["city"], row["reported_name"]

    def normalized(identity):
        return (identity[0], *(term(value) for value in identity[1:]))

    old_keys = [stored(row) for row in previous]
    new_keys = list(map(proposed, rows))
    old_norm = list(map(normalized, old_keys))
    new_norm = list(map(normalized, new_keys))
    old_normalized = Counter(old_norm)
    new_normalized = Counter(new_norm)
    aliases = {}
    for item in (inventory or {}).get("items", []):
        aliases[item["id"]] = {term(label) for label in (item["name"], *item["aliases"])}

    def related(i, j):
        old, new = old_keys[i], new_keys[j]
        if old == new:
            return "exact"
        if old_norm[i] == new_norm[j]:
            return "normalized" if previous[i]["schema_version"] == 1 else None
        names = aliases.get(previous[i].get("food_id"), set())
        if (previous[i]["schema_version"] == 1 and old_norm[i][:-1] == new_norm[j][:-1]
                and rows[j][2].get("food_id") == previous[i].get("food_id")
                and term(old[-1]) in names and term(new[-1]) in names):
            return "inventory_alias"
        return None

    matches = {}
    used = set()
    edges = [[(j, relation) for j in range(len(rows)) if (relation := related(i, j))]
             for i in range(len(previous))]
    for i, candidates in enumerate(edges):
        if len(candidates) > 1 and previous[i]["observation_hash"]:
            strong = [(j, "exact_evidence") for j, relation in candidates if relation == "exact"
                      and previous[i]["observation_hash"] == observation_signature(rows[j][2])]
            if strong:
                edges[i] = strong
    claims = Counter(j for candidates in edges for j, _ in candidates)
    for i, old in enumerate(previous):
        if len(edges[i]) != 1:
            continue
        j, reason = edges[i][0]
        if claims[j] != 1:
            continue
        food = rows[j][2]
        if reason not in ("exact", "exact_evidence"):
            if old_normalized[old_norm[i]] != 1 or new_normalized[new_norm[j]] != 1:
                continue
            if old.get("food_id") and food.get("food_id") and old["food_id"] != food["food_id"]:
                continue
        if not compatible(old, food) or not association_compatible(old, rows[j]):
            continue
        used.add(j)
        matches[i] = (j, reason)

    source_fingerprint = fingerprint(sorted(map(fingerprint, rows)))
    remaining = [j for j in range(len(rows)) if j not in used]
    candidate_sets = {}
    for i, identity in enumerate(old_keys):
        if i in matches:
            continue
        same_seller = [j for j in remaining if new_norm[j][:-1] == old_norm[i][:-1]]
        same_dish = [j for j in remaining if term(new_keys[j][-1]) == term(identity[-1])]
        candidate_sets[i] = sorted(set(same_seller + same_dish))
    competing = Counter(j for indexes in candidate_sets.values() for j in indexes)
    reports = []
    for i, old in enumerate(previous):
        identity = old_keys[i]
        candidate_indexes = [matches[i][0]] if i in matches else candidate_sets[i]
        suggested = []
        for j in candidate_indexes:
            _, seller, food = rows[j]
            suggested.append(dict(seller=seller.get("name"), food=food["raw_name"], fingerprint=fingerprint(rows[j])))
        if i in matches:
            reason = matches[i][1]
        elif not candidate_indexes:
            reason = "missing"
        elif any(new_norm[j] == old_norm[i] and not association_compatible(old, rows[j])
                 for j in candidate_indexes):
            reason = "changed_seller"
        elif any(new_norm[j] == old_norm[i] for j in candidate_indexes):
            reason = "ambiguous_or_conflicting_evidence"
        elif any(term(new_keys[j][-1]) == term(identity[-1]) for j in candidate_indexes):
            reason = "changed_seller"
        elif any(competing[j] > 1 for j in candidate_indexes):
            reason = "possible_merge_or_ambiguous"
        elif len(candidate_indexes) > 1:
            reason = "possible_split"
        else:
            reason = "possible_refinement"
        if i not in matches and not candidate_indexes and remaining:
            suggested = [dict(seller=rows[j][1].get("name"), food=rows[j][2]["raw_name"],
                              fingerprint=fingerprint(rows[j])) for j in remaining]
            reason = "missing_or_changed_context"
        reports.append(dict(platform=key[0], source_id=key[1], observation_id=old["observation_id"],
                            existing_seller=old["seller_name"], existing_food=old["reported_name"],
                            source_fingerprint=source_fingerprint,
                            existing_fingerprint=fingerprint({k: v for k, v in old.items() if k != "reconciliation"}),
                            relationship=reason, candidates=suggested,
                            evidence_counts={field: len(old.get(field, [])) for field in
                                             ("evidence", "ratings", "prices", "claims")},
                            automatic_safe=i in matches, manual_review=i not in matches))
    return reports, {j: previous[i] for i, (j, _) in matches.items()}


def compatible(old, food):
    from decimal import Decimal
    from food_discovery.database.food_evidence import json_evidence

    for field in ("description", "quantity", "unit", "quantity_basis", "uncertainty"):
        value = food.get(field)
        if field == "quantity" and value is not None:
            value = Decimal(value)
        if old[field] is not None and old[field] != value:
            return False
    if any(e not in json_evidence(food.get("evidence", [])) for e in old["evidence"]):
        return False
    for field in ("ratings", "prices", "claims"):
        incoming = Counter(fingerprint(claim) for claim in food.get(field, []))
        prior = Counter(claim["claim_key"].rsplit("-", 1)[0] for claim in old.get(field, []))
        if prior - incoming:
            return False
    return True


def read_decisions(path):
    if path is None:
        return {}
    doc = json.loads(path.read_text())
    if not isinstance(doc, list):
        raise InvalidBatch("Reconciliation decisions must be a JSON array.")
    decisions = {}
    for entry in doc:
        fields = {"platform", "source_id", "observation_id", "existing_fingerprint",
                  "source_fingerprint", "proposed_fingerprints", "operation", "reason"}
        if not isinstance(entry, dict) or set(entry) != fields:
            raise InvalidBatch("Invalid reconciliation decision fields.")
        key = entry["platform"], entry["source_id"], entry["observation_id"]
        proposals = entry["proposed_fingerprints"]
        size = {"preserve": (0, 0), "equivalent": (1, 1), "refine": (1, 1),
                "split": (2, None), "merge": (1, 1), "retire": (0, 0), "reject": (1, None)}
        if (key in decisions or entry["operation"] not in size or not isinstance(entry["reason"], str)
                or not entry["reason"].strip() or not isinstance(proposals, list)
                or len(set(proposals)) != len(proposals)):
            raise InvalidBatch("Invalid or contradictory reconciliation decision.")
        lower, upper = size[entry["operation"]]
        if len(proposals) < lower or (upper is not None and len(proposals) > upper):
            raise InvalidBatch("Wrong number of proposed observations for the reconciliation operation.")
        decisions[key] = entry
    return decisions


def preview(path, platform=None, external_id=None):
    _, videos, groups, assignments, by_resolver, *_ = load_batch(path)
    url = os.getenv("DATABASE_URL")
    if not url:
        raise InvalidBatch("Set DATABASE_URL to the database being reviewed.")
    from food_discovery.discovery.inventory_loader import load_inventories

    inventory = load_inventories()["master_food_inventory.json"]
    report = []
    try:
        with psycopg.connect(url, row_factory=dict_row) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            upgraded = db.execute("SELECT to_regclass('active_food_observations') AS ready").fetchone()["ready"]
            from food_discovery.database.import_identity import plan_sellers

            sources = {}
            for key in videos:
                source = db.execute("SELECT id FROM source_content WHERE platform_id=%s AND external_id=%s", key).fetchone()
                sources[key] = source["id"] if source else None
            carried, conflicts, _, planned = plan_sellers(db, sources, videos, groups, assignments, by_resolver)
            links = review_links(db, videos, assignments, carried, conflicts, planned)
            for key, video in sorted(videos.items()):
                if (platform and key[0] != platform) or (external_id and key[1] != external_id):
                    continue
                prior = prior_foods(db, sources[key], history=bool(upgraded)) if sources[key] else []
                rows = list(incoming_rows(video, key, assignments, links))
                proposals, matches = plan(key, prior, rows, inventory)
                report.extend(proposals)
                candidates = {c["fingerprint"] for r in proposals if r["manual_review"] for c in r["candidates"]}
                for index, entry in enumerate(rows):
                    if index not in matches and fingerprint(entry) not in candidates:
                        _, seller, food = entry
                        report.append(dict(platform=key[0], source_id=key[1], proposed_seller=seller.get("name"),
                                           proposed_food=food["raw_name"], relationship="newly_discovered",
                                           automatic_safe=True, manual_review=False))
    except psycopg.Error as exc:
        raise InvalidBatch(f"Reconciliation preview could not read migration 003 evidence (SQLSTATE {exc.sqlstate}).") from exc
    return report


def reconcile(writer, source, key, rows, proposed, previous, version):
    from psycopg.types.json import Jsonb

    from food_discovery.database.food_evidence import store_foods

    reports, matches = plan(key, previous, proposed, writer.food_inventory)
    by_hash = {}
    for index, entry in enumerate(proposed):
        by_hash.setdefault(fingerprint(entry), []).append(index)
    old_by_id = {row["observation_id"]: row for row in previous}
    consumed = {}
    rejected = set()
    retiring = []
    retained = []

    mention_links = {
        m["id"]: (m["seller_id"], m["seller_location_id"], m["identity_conflict"])
        for m in writer.db.execute("""
            SELECT id,seller_id,seller_location_id,identity_conflict
            FROM seller_mentions WHERE source_content_id=%s
        """, (source,))
    }
    applied_pins = []
    for (assigned, seller, food), (mention_id, _, _) in zip(proposed, rows, strict=True):
        actual = dict(seller, review_link=mention_links[mention_id]) if assigned else seller
        applied_pins.append(fingerprint((assigned, actual, food)))
    projection_pin = fingerprint(sorted(applied_pins))
    for report in reports:
        old_id = report["observation_id"]
        old = old_by_id[old_id]
        decision = writer.decisions.pop((*key, old_id), None)
        if decision is None:
            audit = old.get("reconciliation") or {}
            if audit.get("projection_pin") == projection_pin and audit.get("existing_fingerprint") == report["existing_fingerprint"]:
                for pin in audit.get("held_fingerprints", []):
                    for index, applied in enumerate(applied_pins):
                        if applied != pin:
                            continue
                        if matches.get(index, {}).get("observation_id") == old_id:
                            matches.pop(index)
                        rejected.add(index)
                continue
            if report["manual_review"]:
                raise InvalidBatch(f"Decision required for {key[0]} {key[1]} observation {old_id} ({report['relationship']}).")
            continue
        if (decision["existing_fingerprint"] != report["existing_fingerprint"]
                or decision["source_fingerprint"] != report["source_fingerprint"]):
            raise InvalidBatch(f"Stale reconciliation decision for observation {old_id}.")
        candidates = {row["fingerprint"] for row in report["candidates"]}
        indexes = []
        operation = decision["operation"]
        for pin in decision["proposed_fingerprints"]:
            if pin not in candidates or len(by_hash.get(pin, ())) != 1:
                raise InvalidBatch(f"Stale or ambiguous proposed dish for observation {old_id}.")
            index = by_hash[pin][0]
            previous_use = consumed.get(index)
            if previous_use is not None and (operation, previous_use) != ("merge", "merge"):
                raise InvalidBatch("Contradictory decisions claim the same proposed dish.")
            consumed[index] = operation
            indexes.append(index)
        held_indexes = []
        for i, match in list(matches.items()):
            if match["observation_id"] == old_id:
                matches.pop(i)
                held_indexes.append(i)
        if operation == "equivalent":
            index = indexes[0]
            if not compatible(old, rows[index][2]):
                raise InvalidBatch("Equivalent dishes must retain existing evidence and seller mention.")
            matches[index] = old
            retained.append((old_id, dict(decision, replacement_observation_ids=[old_id])))
        elif operation in ("reject", "preserve"):
            suppressed = set(indexes + held_indexes)
            if operation == "preserve":
                for j in range(len(rows)):
                    assigned, seller, food = proposed[j]
                    before = (old["seller_name"], old["address"], old["city"], old["reported_name"])
                    after = (seller.get("name"), seller.get("address"), seller.get("city"), food["raw_name"])
                    if assigned == (old["seller_mention_id"] is not None) and tuple(map(term, before)) == tuple(map(term, after)):
                        suppressed.add(j)
            rejected.update(suppressed)
            retained.append((old_id, dict(decision, projection_pin=projection_pin,
                                          held_fingerprints=[applied_pins[i] for i in sorted(suppressed)])))
        else:
            retiring.append((old_id, decision, indexes))
    merge_counts = Counter(i for _, decision, indexes in retiring if decision["operation"] == "merge" for i in indexes)
    if any(count < 2 for count in merge_counts.values()):
        raise InvalidBatch("A merge requires decisions from at least two existing observations.")
    for index in rejected:
        if index in matches or consumed.get(index) in ("refine", "split", "merge", "equivalent"):
            raise InvalidBatch("Contradictory reconciliation would suppress a claimed dish.")
    for index, old in matches.items():
        mention = rows[index][0]
        if (old["seller_mention_id"] is None) != (mention is None):
            raise InvalidBatch(f"Changed seller assignment for observation {old['observation_id']}.")
        if old["seller_mention_id"] != mention:
            current = writer.db.execute(
                "SELECT seller_id,seller_location_id FROM seller_mentions WHERE id=%s", (mention,)
            ).fetchone()
            if not current or not old["seller_id"] or (
                current["seller_id"], current["seller_location_id"]
            ) != (old["seller_id"], old["seller_location_id"]):
                raise InvalidBatch(f"Changed seller association for observation {old['observation_id']}.")
    next_slot = writer.db.execute("""
        SELECT COALESCE(max(position)+1,0) AS n FROM food_observations WHERE source_content_id=%s
    """, (source,)).fetchone()["n"]
    kept = [i for i in range(len(rows)) if i not in rejected]
    ids = dict(zip(kept, store_foods(writer, source, [rows[i] for i in kept], previous, version,
                                    matches={j: matches[i] for j, i in enumerate(kept) if i in matches},
                                    next_slot=next_slot), strict=True))
    for old_id, audit in retained:
        writer.db.execute("UPDATE food_observations SET reconciliation=%s WHERE observation_id=%s",
                          (Jsonb(audit), old_id))
    for old_id, decision, indexes in retiring:
        audit = dict(decision, replacement_observation_ids=[ids[i] for i in indexes])
        writer.db.execute("""
            UPDATE food_observations SET retired_at=transaction_timestamp(), reconciliation=%s
            WHERE observation_id=%s
        """, (Jsonb(audit), old_id))
        writer.counts["retired"] += 1
