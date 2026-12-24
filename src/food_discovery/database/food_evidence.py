"""Give a reported dish a stable source-local slot across extraction reordering."""
from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
import json

from psycopg import sql
from psycopg.types.json import Jsonb

from food_discovery.database.import_artifacts import InvalidBatch


def canonical(value):
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":"))


def prior_foods(db, source_id, *, history=False):
    relation = "active_food_observations" if history else "food_observations"
    return db.execute(sql.SQL("""
        SELECT f.*, m.reported_name AS seller_name, m.reported_address AS address, m.reported_city AS city,
               m.seller_id, m.seller_location_id, (to_jsonb(m) - 'is_current') AS seller_evidence,
               COALESCE((SELECT jsonb_agg(to_jsonb(r) ORDER BY claim_key) FROM food_ratings r
                         WHERE r.observation_id=f.observation_id), '[]') AS ratings,
               COALESCE((SELECT jsonb_agg(to_jsonb(p) ORDER BY claim_key) FROM food_prices p
                         WHERE p.observation_id=f.observation_id), '[]') AS prices,
               COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY claim_key) FROM food_claims c
                         WHERE c.observation_id=f.observation_id), '[]') AS claims
        FROM {} f LEFT JOIN seller_mentions m ON m.id=f.seller_mention_id
        WHERE f.source_content_id=%s ORDER BY f.position
    """).format(sql.Identifier(relation)), (source_id,)).fetchall()


def json_evidence(values):
    # Source times are display offsets. Monetary and rating values stay exact in numeric columns.
    return json.loads(json.dumps(values, default=float))


def seller_evidence(mentions):
    """Count facts by reported seller before its positional mention rows are updated."""
    facts = Counter()
    for row in mentions:
        key = (row.get("name"), row.get("address"), row.get("city"))
        for field in ("business_handles","claims","dietary_attributes"):
            facts.update((key,field,canonical(json_evidence(item))) for item in row.get(field) or [])
        for field,scope in (("rating","rating_scale"),("price","currency")):
            if row.get(field) is not None:
                facts[(key,field,row[field],row.get(scope))] += 1
    return facts


def protect_seller_evidence(writer, source_id, mentions):
    rows = writer.db.execute("""
        SELECT reported_name AS name, reported_address AS address,reported_city AS city,
               rating,rating_scale,price,currency,business_handles,claims,dietary_evidence AS dietary_attributes
        FROM seller_mentions WHERE source_content_id=%s
    """,(source_id,)).fetchall()
    if seller_evidence(rows) - seller_evidence(mentions):
        raise InvalidBatch("Import would remove or move existing seller evidence. Review and reconcile the batch.")


def store_claims(writer, observation_id, food, mention_id):
    for field, table in (("prices","food_prices"), ("ratings","food_ratings"), ("claims","food_claims")):
        counts = Counter()
        keys = []
        for claim in food.get(field, []):
            digest = hashlib.sha256(canonical(claim).encode()).hexdigest()
            counts[digest] += 1
            key = f"{digest}-{counts[digest]}"
            keys.append(key)
            fields = dict(claim, evidence=Jsonb(json_evidence(claim["evidence"])))
            if writer.history and field == "prices":
                from food_discovery.database.price_context import amount_basis, currency_context

                fields.update(inferred_currency=None, currency_basis=None, amount_basis=amount_basis(claim))
                fields.update(currency_context(writer.db, mention_id, claim))
            writer.upsert(table, dict(observation_id=observation_id, claim_key=key), fields)
        obsolete = sql.SQL(" FROM {} WHERE observation_id=%s AND NOT (claim_key=ANY(%s::text[]))").format(sql.Identifier(table))
        if writer.db.execute(sql.SQL("SELECT 1")+obsolete,(observation_id,keys)).fetchone():
            raise InvalidBatch(f"Import would remove existing {table} evidence. Batch rolled back.")


def observation_signature(food):
    # Use the reported observation, independently of mapping, source-list order or claim ordering.
    def stable(value):
        if isinstance(value, list):
            return sorted((stable(v) for v in value), key=canonical)
        if isinstance(value, dict):
            return {k:stable(v) for k,v in value.items()}
        return value
    fields = {k:food[k] for k in ("name","description","quantity","unit","quantity_basis","uncertainty",
                                   "ratings","prices","claims","evidence") if k in food}
    return hashlib.sha256(canonical(stable(fields)).encode()).hexdigest()


def store_foods(writer, source_id, rows, previous, version, *, matches=None, next_slot=None):
    prior = defaultdict(list)
    for row in previous:
        key = (row["seller_mention_id"] is not None, row["seller_name"], row["address"], row["city"], row["reported_name"])
        prior[key].append(row)
    if next_slot is None:
        next_slot = max((row["position"] for row in previous), default=-1) + 1
    remaining = {row["position"] for row in previous}
    def identity(row):
        mention, seller, food = row
        return mention is not None, seller.get("name"), seller.get("address"), seller.get("city"), food["raw_name"]
    identities = Counter(map(identity, rows))

    observation_ids = []
    for index, entry in enumerate(rows):
        mention, seller, food = entry
        key = identity(entry)
        candidates = prior[key]
        old = candidates[0] if len(candidates) == identities[key] == 1 else None
        fingerprint = observation_signature(food)
        if old is None:
            old = next((r for r in candidates if r["position"] in remaining and r["observation_hash"] == fingerprint), None)
        fields = dict(observation_hash=fingerprint, seller_mention_id=mention, reported_name=food["raw_name"], food_id=food.get("food_id"),
                      category_id=food.get("category_id"), schema_version=version,
                      evidence=Jsonb(json_evidence(food.get("evidence", []))))
        for field in ("description","quantity","unit","quantity_basis","uncertainty"):
            fields[field] = food.get(field)
        if matches is not None:
            old = matches.get(index)
        if old:
            position = old["position"]
            remaining.remove(position)
            for field in ("description","quantity","unit","quantity_basis","uncertainty"):
                value = fields[field]
                if field == "quantity" and value is not None:
                    value = Decimal(value)
                if old[field] is not None and old[field] != value:
                    raise InvalidBatch("Changed existing dish details. Review and reconcile the batch.")
            if old["schema_version"] > version or any(e not in fields["evidence"].obj for e in old["evidence"]):
                raise InvalidBatch("Import would discard dish provenance.")
        else:
            position = next_slot
            next_slot += 1
        oid = writer.upsert("food_observations", dict(source_content_id=source_id, position=position), fields,
                            returning="observation_id")
        store_claims(writer, oid, food, mention)
        observation_ids.append(oid)
    if remaining and matches is None:
        raise InvalidBatch("Cannot uniquely retain existing food_observations. Batch rolled back.")
    return observation_ids
