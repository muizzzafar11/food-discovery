"""Source-scoped semantic quality and review using saved application artifacts."""

from argparse import Namespace
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

from food_discovery.database.price_context import amount_basis
from food_discovery.discovery.creator_inventory import SOURCES, read_optional
from food_discovery.discovery.review_duplicates import inspect_reviews
from food_discovery.extraction.observations import normalized_rating
from food_discovery.pipelines.quality import quality


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def review_item(kind, platform, source_id, existing, reason, *, proposed=None, evidence=None, severity="medium"):
    identifier = {"type": kind, "platform": platform, "source_id": source_id, "existing": existing}
    return {"id": fingerprint(identifier), **identifier, "severity": severity, "proposed": proposed,
            "evidence": evidence, "reason": reason, "recommended_action": "Verify local source evidence before approving.",
            "fingerprint": fingerprint({**identifier, "evidence": evidence, "proposed": proposed})}


def ratio(numerator, denominator):
    return round(100 * numerator / denominator, 2) if denominator else None


def valid_url(value):
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme in ("https", "http") and bool(parts.hostname) and not parts.username
    except ValueError:
        return False


def prices_and_evidence(platform, video):
    """Retain record-level scopes and count an evidence reference for each owner."""
    records = []

    def add(scope, owner, kind, value, **position):
        records.append(dict(platform=platform, source_id=video["source_id"], scope=scope,
                            owner=owner, kind=kind, value=value, **position))

    def dish(food, owner, location):
        if not isinstance(food, dict):
            return
        position = {**location, "food": food["name"]}
        for kind in ("ratings", "prices", "claims"):
            for detail_index, value in enumerate(food.get(kind, [])):
                add("dish", owner, kind, value, detail_index=detail_index, **position)
        for index, value in enumerate(food.get("evidence", [])):
            add("dish", owner, "evidence", value, detail_index=index, **position)

    for index, seller in enumerate(video["sellers"]):
        owner = seller["name"]
        for key, kind in (("price", "prices"), ("rating", "ratings")):
            if seller.get(key) is not None:
                companion = "currency" if key == "price" else "rating_scale"
                add("seller", owner, kind, {key: seller[key], companion: seller.get(companion)}, seller_index=index)
        for n, value in enumerate(seller.get("claims", [])):
            add("seller", owner, "claims", value, seller_index=index, detail_index=n)
        for food_index, food in enumerate(seller["food_items"]):
            dish(food, owner, dict(seller_index=index, food_index=food_index))
    for food_index, food in enumerate(video["unassigned_food_items"]):
        dish(food, None, dict(seller_index=None, food_index=food_index))
    return records


def data_quality(source=None, data=Path("data"), *, include_review=False, database=False):
    report = quality(source, data)
    selected = (source,) if source else SOURCES
    counts, review, scoped = Counter(), [], []
    unmapped = Counter()
    provenance_issues = []
    for platform in selected:
        def read(stage):
            return read_optional(data / stage / f"{platform}.json", {})
        processed, extracted, mapped = (read(stage) for stage in ("processed", "extracted", "mapped"))
        processed_ids = {v["source_id"] for v in processed.get("videos", [])}
        counts["content"] += len(processed_ids)
        for row in processed.get("videos", []):
            counts["invalid_or_missing_url"] += not valid_url(row.get("url"))
            counts["missing_author"] += not bool(row.get("author_id"))
        counts["orphan_extractions"] += sum(v["source_id"] not in processed_ids for v in extracted.get("videos", []))
        for video in extracted.get("videos", []):
            provenance = extracted.get("provenance", {}).get(video["source_id"])
            counts["missing_provenance"] += provenance is None
            counts["transcript_enhanced"] += bool(provenance and provenance.get("transcript_used"))
            counts["caption_only"] += bool(provenance and not provenance.get("transcript_used"))
            scoped.extend(prices_and_evidence(platform, video))
        from food_discovery.pipelines.extraction_pipeline import mention_fingerprint_audit
        provenance_issues.extend(mention_fingerprint_audit(platform, data))
        for video in mapped.get("videos", []):
            foods = [(None, dish) for dish in video["mapped_unassigned_food_items"]]
            counts["unassigned_foods"] += len(foods)
            foods.extend((seller["name"], dish) for seller in video["sellers"] for dish in seller["mapped_food_items"])
            for index, (seller, dish) in enumerate(foods):
                counts["foods"] += 1
                counts["mapped_foods"] += bool(dish["category_id"])
                counts["category_only"] += bool(dish["category_id"] and not dish["food_id"])
                counts["exact_item"] += dish.get("match_reason") == "canonical_name"
                counts["alias_item"] += dish.get("match_reason") == "alias_or_normalized_form"
                counts["mapped_to_item"] += bool(dish["food_id"])
                if not dish["category_id"]:
                    unmapped[dish["raw_name"]] += 1
                    existing = {"name": dish["raw_name"], "seller": seller, "index": index}
                    review.append(review_item("food_mapping", platform, video["source_id"], existing,
                                              "Food mapping is " + dish["match_type"], evidence=dish.get("evidence")))
    for row in scoped:
        kind, value = row["kind"], row["value"]
        scope = row["scope"]
        counts[f"{scope}_{kind}"] += 1
        if kind != "evidence":
            counts["nested_evidence"] += len(value.get("evidence", []))
        if scope == "dish" and kind == "ratings":
            score, scale = value["score"], value["scale"]
            counts["known_rating_scale"] += scale is not None
            counts["unknown_rating_scale"] += scale is None
            counts["attributed_dish_ratings"] += value["reviewer"] != "unidentified"
            normalized = normalized_rating(score, scale)
            counts["invalid_dish_ratings"] += scale is not None and normalized is None
            counts["eligible_dish_ratings"] += (normalized is not None and value["reviewer"] == "creator"
                                                 and bool(value["evidence"]))
        if kind == "prices":
            counts["reported_currency"] += bool(value.get("currency"))
            counts["unspecified_currency"] += not bool(value.get("currency"))
            if scope == "dish":
                counts["price_" + value["kind"]] += 1
                counts["price_basis_" + amount_basis(value)] += 1
        if kind == "claims":
            counts["claim_" + value["kind"]] += 1
            counts["claim_missing_evidence"] += not value.get("evidence")
    resolved = read_optional(data / "resolved/sellers.json", {})
    for row in resolved.get("unresolved_sellers", []):
        if row["source"] in selected:
            review.append(review_item("unresolved_seller", row["source"], row["source_id"],
                                      {"name": row["seller"].get("name"), "index": row["seller_index"]},
                                      row["reason"], evidence={k: row["seller"].get(k) for k in
                                                              ("address", "city", "business_handles")}))
    for row in resolved.get("identity_candidates", []):
        review.append(review_item("seller_identity", None, None, row["sellers"], "Possible common identity.",
                                  evidence=row["evidence"]))
    for row in inspect_reviews(data, source)["pairs"]:
        if row["status"] == "potential":
            review.append(review_item("duplicate_review", *row["members"][0], row["members"],
                                      "Potential cross-platform repost.",
                                      evidence={key: row[key] for key in
                                                ("evidence", "shared_dishes", "publication_dates", "evidence_fingerprint")}))
    for row in read_optional(data / "creators/candidates.json", {}).get("candidates", []):
        if any(ref["source"] in selected for ref in row["profiles"]):
            review.append(review_item("creator_identity", None, None, row["profiles"],
                                      "Cross-platform ownership requires confirmation.", evidence=row["evidence"]))
    report["metrics"] = dict(counts, food_mapping_percent=ratio(counts["mapped_foods"], counts["foods"]),
                             food_item_percent=ratio(counts["mapped_to_item"], counts["foods"]),
                             unmapped_food_names=unmapped.most_common())
    report["mention_provenance"] = provenance_issues
    report["review_counts"] = dict(Counter(item["type"] for item in review))
    if include_review:
        report["review_queue"] = sorted(review, key=lambda row: (row["severity"], row["type"], row["id"]))
    if database:
        from food_discovery.database.audit import configured_report
        args = Namespace(host=None, port=None, user=None, database=None, data_directory=None,
                         check="all", batch=None)
        db = configured_report(args)
        report["database"] = {key: db[key] for key in ("identity", "capabilities", "findings",
                                                      "mention_membership", "food_history") if key in db}
        report["database"]["table_counts"] = db["catalog"]["table_counts"]
    return report
