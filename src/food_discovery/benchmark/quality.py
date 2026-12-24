"""Deterministic paired comparison for local extraction."""

import json
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from itertools import combinations

from food_discovery.extraction.inputs import SOURCE_URL
from food_discovery.mapping.inventory_mapper import food_term
from food_discovery.matching.normalization import normalize_business_name, normalize_text

REVIEW_ONLY = {"summary", "description", "excerpt"}


def scores(reference, candidate, matched):
    precision = matched / candidate if candidate else None
    recall = matched / reference if reference else None
    return {
        "reference": reference, "candidate": candidate, "matched": matched,
        "missing": reference - matched, "additional": candidate - matched,
        "precision": precision, "recall": recall,
        "f1": 2 * matched / (reference + candidate) if reference + candidate else None,
    }


def safe(value):
    if isinstance(value, str):
        return SOURCE_URL.sub("[URL]", value)[:240]
    if isinstance(value, dict):
        return {key: safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [safe(item) for item in value]
    return value


def canonical(value, *, exact=False, field=None):
    if not exact and (field in ("amount", "quantity", "price") or type(value) in (int, float)):
        try:
            number = Decimal(str(value))
            if number.is_finite():
                return {"number": str(number.normalize()) if number else "0"}
        except InvalidOperation:
            pass
    if isinstance(value, str) and not exact:
        return normalize_text(value)
    if isinstance(value, dict):
        return {key: canonical(item, exact=exact, field=key) for key, item in value.items()
                if key not in REVIEW_ONLY and key not in ("start_seconds", "end_seconds")}
    if isinstance(value, list):
        return sorted((canonical(item, exact=exact, field=field) for item in value), key=encoded)
    return value


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def pair(reference, candidate, keys):
    """Use unique identity rules in order. Each candidate index can match once."""
    remaining = set(range(len(candidate)))
    found = {}
    for key in keys:
        for i, item in enumerate(reference):
            if i in found or not (identity := key(item)):
                continue
            matches = [j for j in sorted(remaining) if key(candidate[j]) == identity]
            if matches:
                found[i] = matches[0]
                remaining.remove(matches[0])
    return found


def food_id(food):
    if food.get("match_type") in ("exact_or_alias", "compound"):
        return food.get("food_id")
    return None


def compare_video(reference, candidate, video):
    metrics = defaultdict(Counter)
    differences = []
    evidence = [(field, video.get(field) or "") for field in ("title", "description", "transcript")]

    def direct_evidence(value):
        snippets = []
        if isinstance(value, dict):
            candidates = [value, *value.get("evidence", [])]
            for candidate in candidates:
                text = candidate.get("excerpt") or candidate.get("name")
                if isinstance(text, str):
                    snippets.append((candidate.get("source"), text))
        elif isinstance(value, str):
            snippets.append((None, value))
        for origin, raw in snippets:
            phrase = normalize_text(raw)
            for field, text in evidence:
                label = "caption" if field == "description" else field
                if origin is not None and origin != label:
                    continue
                if phrase and f" {phrase} " in f" {normalize_text(text)} ":
                    return {"origin": label, "excerpt": safe(raw)}
        return None

    def compare(kind, scope, left, right, *, keys=(), literal=None):
        a = [encoded(canonical(value, field=kind)) for value in left]
        b = [encoded(canonical(value, field=kind)) for value in right]
        pairs = pair(left, right, keys) if keys else pair(a, b, (lambda value: value,))
        if literal is None:
            literal = lambda value: encoded(canonical(value, exact=True, field=kind))
        exact = sum(literal(left[i]) == literal(right[j]) for i, j in pairs.items())
        metrics[kind].update(reference=len(left), candidate=len(right), matched=len(pairs), exact=exact)
        for side, values, matched in (("missing", left, pairs), ("additional", right, pairs.values())):
            for i, value in enumerate(values):
                if i in matched:
                    continue
                source_excerpt = direct_evidence(value)
                differences.append({
                    "field": kind, "scope": safe(scope), "difference": side,
                    "codex": safe(value) if side == "missing" else None,
                    "ollama": safe(value) if side == "additional" else None,
                    "source_evidence": source_excerpt,
                    "severity": "high" if kind in {"seller", "food", "rating", "ratings", "price", "prices",
                                                    "claims", "dietary_attributes", "food_id"} else "medium",
                    "reason": ("Source phrase is present. Verify factual scope and attribution." if source_excerpt
                               else "Check scope and support against the original source."),
                })
        return pairs

    def fields(left, right, scope, skip=()):
        for key in sorted((left.keys() | right.keys()) - set(skip) - REVIEW_ONLY):
            def values(row):
                value = row.get(key)
                return value if isinstance(value, list) else [] if value is None else [value]
            compare(key, scope, values(left), values(right))

    def food(left, right, scope):
        matches = compare("food", scope, left, right, keys=(
            lambda x: x["name"], lambda x: food_term(x["name"]), food_id,
        ), literal=lambda x: x["name"])
        for i, j in matches.items():
            fields(left[i], right[j], f"{scope}/{left[i]['name']}",
                   ("name", "raw_name", "match_reason", "match_type"))
        for items, matched, baseline in ((left, matches, True), (right, matches.values(), False)):
            for index, item in enumerate(items):
                if index not in matched:
                    fields(item if baseline else {}, {} if baseline else item,
                           f"{scope}/{item['name']}", ("name", "raw_name", "match_reason", "match_type"))

    candidate = candidate or {}
    left_sellers, right_sellers = reference["sellers"], candidate.get("sellers", [])
    def identity(seller):
        return normalize_business_name(seller["name"]) or (
            (normalize_text(seller["address"]), normalize_text(seller["city"])) if seller["address"] else None
        )
    def unnamed_identity(seller):
        if seller["name"]:
            return None
        fields = ("price", "currency", "rating", "rating_scale", "city", "type")
        values = {field: seller.get(field) for field in fields}
        if values["price"] is None and values["rating"] is None:
            return None
        values["food"] = sorted(food_term(food["name"]) for food in seller["mapped_food_items"])
        return encoded(canonical(values))

    seller_pairs = compare("seller", "video", left_sellers, right_sellers, keys=(
        lambda s: (s["name"], s["address"]) if s["name"] and s["address"] else None,
        lambda s: s["name"], identity, unnamed_identity,
    ), literal=lambda s: (s["name"], s["address"]))
    for i, j in seller_pairs.items():
        a, b = left_sellers[i], right_sellers[j]
        scope = a["name"] or f"unnamed seller {i + 1}"
        fields(a, b, scope, ("name", "food_items", "mapped_food_items"))
        food(a["mapped_food_items"], b["mapped_food_items"], scope)
    for sellers, matched, baseline in ((left_sellers, seller_pairs, True),
                                      (right_sellers, seller_pairs.values(), False)):
        for i, seller in enumerate(sellers):
            if i not in matched:
                scope = seller["name"] or f"unnamed seller {i + 1}"
                fields(seller if baseline else {}, {} if baseline else seller,
                       scope, ("name", "food_items", "mapped_food_items"))
                items = seller["mapped_food_items"]
                food(items if baseline else [], [] if baseline else items, scope)
    food(reference["mapped_unassigned_food_items"], candidate.get("mapped_unassigned_food_items", []),
         "unassigned")
    compare("events", "video", reference["events"], candidate.get("events", []))
    compare("needs_more_information", "video", [reference["needs_more_information"]],
            [candidate["needs_more_information"]] if candidate else [])
    return dict(metrics), differences, seller_pairs


def aggregates(rows):
    sums = defaultdict(Counter)
    for row in rows:
        for field, values in row["metrics"].items():
            sums[field].update(values)
    output = {}
    for field, total in sums.items():
        micro = scores(total["reference"], total["candidate"], total["matched"])
        per_video = [scores(m["reference"], m["candidate"], m["matched"])
                     for row in rows if (m := row["metrics"].get(field))]
        averages = {}
        for metric in ("precision", "recall", "f1"):
            values = [m[metric] for m in per_video if m[metric] is not None]
            averages[metric] = sum(values) / len(values) if values else None
        denominator = max(total["candidate"], total["reference"])
        output[field] = {**micro, "macro": averages, "exact_matches": total["exact"],
                         "normalized_matches": total["matched"],
                         "exact_agreement": total["exact"] / denominator if denominator else None,
                         "normalized_agreement": total["matched"] / denominator if denominator else None}
    return output


def membership(resolved, translated=None):
    groups, mentions = set(), set()
    cross_platform = 0
    for group in resolved["sellers"]:
        keys = [(m["source"], m["source_id"], m["seller_index"]) for m in group["mentions"]]
        cross_platform += len({key[0] for key in keys}) > 1
        if translated is not None:
            keys = [translated.get(key, (*key, "unmatched")) for key in keys]
        mentions.update(keys)
        groups.update(frozenset(edge) for edge in combinations(keys, 2))
    return groups, mentions, cross_platform


def cohort(video, reference):
    sellers = reference["sellers"] if reference else []
    foods = [*reference.get("unassigned_food_items", []),
             *(item for seller in sellers for item in seller["food_items"])] if reference else []
    words = len(video.get("transcript", "").split())
    return [
        "transcript" if words else "caption-only",
        *(["long-transcript" if words >= 350 else "short-transcript"] if words else []),
        "no-named-seller" if not any(s["name"] for s in sellers) else
        "multi-seller" if len(sellers) > 1 else "single-seller",
        *(["multiple-prices"] if sum(len(f.get("prices", [])) for f in foods)
          + sum(s.get("price") is not None for s in sellers) > 1 else []),
        *(["dish-ratings"] if any(f.get("ratings") for f in foods) else []),
        *(["dietary-claims"] if any(f.get("claims") for f in foods)
          or any(s.get("dietary_attributes") for s in sellers) else []),
    ]
