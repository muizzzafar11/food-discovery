"""Validate structured claims and locate quoted evidence in stored source text."""
from decimal import Decimal
from math import isfinite
import re


def foods(video):
    for seller in video["sellers"]:
        yield from seller["food_items"]
    yield from video["unassigned_food_items"]


def decimal_amount(value, *, positive=False):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,8})?", value):
        raise ValueError("Expected an unsigned decimal string")
    number = Decimal(value)
    if positive and not number:
        raise ValueError("Expected a positive quantity")
    return number


def validate_food(food):
    if not food["name"].strip():
        raise ValueError("A food observation requires a reported name")
    if food["quantity"] is not None:
        decimal_amount(food["quantity"], positive=True)
    for rating in food["ratings"]:
        score, scale = rating["score"], rating["scale"]
        if score < 0 or scale is not None and (scale <= 0 or score > scale):
            raise ValueError("Dish rating outside its reported scale")
    for price in food["prices"]:
        amount = decimal_amount(price["amount"])
        if price["kind"] == "discount_percent" and (amount > 100 or price["currency"] is not None):
            raise ValueError("Invalid discount percentage")
        if price["quantity"] is not None:
            decimal_amount(price["quantity"], positive=True)
        if price["currency"] is not None and not re.fullmatch("[A-Z]{3}", price["currency"]):
            raise ValueError("Invalid price currency")


def words(text):
    return " ".join(text.casefold().split())


def locate_excerpt(excerpt, segments):
    """Return only a unique token-bounded match, possibly crossing adjacent segments."""
    if not isinstance(segments, list):
        return {}
    tokens, owners = [], []
    for index, segment in enumerate(segments):
        if not isinstance(segment,dict) or not isinstance(segment.get("text"),str):
            return {}
        parts = words(segment["text"]).split()
        tokens.extend(parts)
        owners.extend([index] * len(parts))
    needle = words(excerpt).split()
    if not needle:
        return {}
    hits = [i for i, token in enumerate(tokens) if token == needle[0] and tokens[i:i+len(needle)] == needle]
    if len(hits) != 1:
        return {}
    i = hits[0]
    matched = segments[owners[i]:owners[i+len(needle)-1]+1]
    end = None
    for segment in matched:
        start, finish = segment.get("start_seconds"), segment.get("end_seconds")
        if any(type(v) not in (int, float, Decimal) or not isfinite(v) for v in (start, finish)):
            return {}
        if not 0 <= start < finish or end is not None and finish < end:
            return {}
        end = finish
    return dict(start_seconds=matched[0]["start_seconds"], end_seconds=end)


def evidence_quality(origin, transcript):
    labels = {str(transcript.get(k,"")).casefold() for k in ("method","subtitle_source","subtitle_source_label")}
    if origin == "transcript" and labels & {"whisper","asr","automatic","auto-generated","automatic speech recognition"}:
        return "automatically_transcribed"
    return "reported"


def attribute_evidence(video, input_row, transcript):
    if video.get("schema_version") == 2:
        video["unassigned_food_items"] = merge_duplicate_evidence(video["unassigned_food_items"])
        for seller in video["sellers"]:
            seller["food_items"] = merge_duplicate_evidence(seller["food_items"])
    claims = []
    for seller in video["sellers"]:
        claims.extend(seller.get("claims", []))
    for food in foods(video):
        if isinstance(food, dict):
            claims.extend([food, *food["ratings"], *food["prices"], *food["claims"]])
    for claim in claims:
        for evidence in claim["evidence"]:
            source = evidence["source"]
            excerpt = words(evidence["excerpt"])
            field = "description" if source == "caption" else source
            text = transcript.get("transcript") if source == "transcript" else input_row.get(field)
            if not excerpt or len(evidence["excerpt"]) > 300 or excerpt not in words(text or ""):
                raise ValueError("Evidence excerpt absent from attributed source")
            evidence["quality"] = evidence_quality(source, transcript)
            if source == "transcript":
                evidence.update(locate_excerpt(excerpt, transcript.get("segments") or []))


def verify_saved_evidence(claim, source, transcript):
    for evidence in claim.get("evidence",[]):
        origin = evidence["source"]
        text = transcript.get("transcript") if origin == "transcript" else source.get("description" if origin == "caption" else "title")
        if not words(evidence["excerpt"]) or words(evidence["excerpt"]) not in words(text or ""):
            raise ValueError("Stored evidence excerpt absent from its source")
        if "quality" in evidence and evidence["quality"] != evidence_quality(origin,transcript):
            raise ValueError("Stored evidence quality disagrees with source metadata")
        if "start_seconds" in evidence or "end_seconds" in evidence:
            located = locate_excerpt(evidence["excerpt"],transcript.get("segments",[]))
            if origin != "transcript" or not located or any(Decimal(str(v)) != evidence.get(k) for k,v in located.items()):
                raise ValueError("Stored evidence timestamps do not match transcript segments")


def validate_stored_food(food):
    from copy import deepcopy
    from food_discovery.validation.extraction_validator import SCHEMA, validate_shape
    checked = deepcopy(food)
    for claim in [checked,*checked["ratings"],*checked["prices"],*checked["claims"]]:
        for evidence in claim["evidence"]:
            if evidence.pop("quality", "reported") not in {"reported","automatically_transcribed"}:
                raise ValueError("Invalid evidence quality")
            if "start_seconds" in evidence or "end_seconds" in evidence:
                start, end = evidence.pop("start_seconds",None), evidence.pop("end_seconds",None)
                if (evidence.get("source") != "transcript" or
                    any(type(v) not in (int,float,Decimal) or not isfinite(v) for v in (start,end)) or
                    not 0 <= start < end):
                    raise ValueError("Invalid evidence timestamps")
            if not isinstance(evidence["excerpt"],str) or not evidence["excerpt"].strip():
                raise ValueError("Empty supporting excerpt")
    validate_shape(checked, SCHEMA["$defs"]["food"], "Food")
    validate_food(checked)


def normalized_rating(score, scale):
    if score is None or scale is None or not 0 <= score <= scale or scale <= 0:
        return None
    return Decimal(str(score)) / Decimal(str(scale))


def per_unit_price(price):
    if not price.get("quantity") or price["kind"] in ("discount_amount","discount_percent") or price["context"] == "ambiguous":
        return None
    return decimal_amount(price["amount"]) / decimal_amount(price["quantity"], positive=True)


def merge_duplicate_evidence(items):
    """Combine identical reported dishes when only their source excerpts differ."""
    import json
    def without_evidence(value):
        if isinstance(value, dict):
            return {k:without_evidence(v) for k,v in value.items() if k != "evidence"}
        if isinstance(value, list):
            return [without_evidence(v) for v in value]
        return value

    unique = {}
    for item in items:
        key = json.dumps(without_evidence(item), sort_keys=True)
        prior = unique.setdefault(key, item)
        if prior is item:
            continue
        for left,right in [(prior,item), *(pair for field in ("ratings","prices","claims")
                                           for pair in zip(prior[field],item[field],strict=True))]:
            for entry in right["evidence"]:
                if entry not in left["evidence"]:
                    left["evidence"].append(entry)
    return list(unique.values())
