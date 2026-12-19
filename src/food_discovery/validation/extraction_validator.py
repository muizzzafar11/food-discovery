"""Validate extraction identity before accepting any model-produced records."""

from collections import Counter
from decimal import Decimal
from copy import deepcopy
import json
from math import isfinite
from pathlib import Path
import re


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "extraction_schema.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VIDEO_SCHEMA = SCHEMA["properties"]["videos"]["items"]


def legacy_video_schema():
    legacy = deepcopy(VIDEO_SCHEMA)
    legacy["required"].remove("schema_version")
    del legacy["properties"]["schema_version"]
    legacy["properties"]["unassigned_food_items"]["items"] = {"type": "string"}
    legacy["properties"]["sellers"]["items"]["properties"]["food_items"]["items"] = {"type": "string"}
    seller = legacy["properties"]["sellers"]["items"]
    for field in ("business_handles","claims"):
        seller["required"].remove(field)
        del seller["properties"][field]
    return legacy


LEGACY_SCHEMA = legacy_video_schema()


def video_schema(video):
    return VIDEO_SCHEMA if video.get("schema_version") == 2 else LEGACY_SCHEMA


class BatchIntegrityError(ValueError):
    """The response cannot safely be associated with the requested input."""

    def __init__(self, reason, record_index=None):
        super().__init__(reason)
        self.record_index = record_index


class RecordValidationError(ValueError):
    def __init__(self, reason, seller_index=None):
        super().__init__(reason)
        self.seller_index = seller_index


class RatingPairError(ValueError):
    def __init__(self, reason, field):
        super().__init__(reason)
        self.field = field


def is_number(value):
    try:
        return type(value) in (int, float, Decimal) and isfinite(value)
    except OverflowError:
        return False


def validate_rating(item, *, require_pair=False):
    rating = item["rating"]
    scale = item["rating_scale"]

    if scale is not None and (not is_number(scale) or scale <= 0):
        raise RatingPairError("Rating scale must be a finite positive number", "rating_scale")

    if rating is None:
        if require_pair and scale is not None:
            raise RatingPairError("Rating scale requires a rating", "rating")
        return
    if not is_number(rating):
        raise RatingPairError("Rating must be a finite number", "rating")
    if scale is None:
        raise RatingPairError("Rating requires an explicit scale", "rating_scale")
    if not 0 <= rating <= scale:
        raise RatingPairError("Rating must be within its reported scale", "rating")


def validate_seller(seller):
    validate_rating(seller, require_pair=True)

    price = seller["price"]
    currency = seller["currency"]

    if price is not None and (not is_number(price) or price < 0):
        raise ValueError("Price must be a nonnegative number")

    if currency is not None and (
        not isinstance(currency, str) or len(currency) != 3 or not currency.isascii()
        or not currency.isalpha() or not currency.isupper()
    ):
        raise ValueError("Currency must be a three-letter uppercase code")

    if not (seller["name"] or "").strip() and (
        not (seller["address"] or "").strip() and price is None and seller["rating"] is None
    ):
        raise ValueError("Unnamed seller has no distinguishing information")


def validate_shape(value, schema, label="Video", seller_index=None, *, inspect_seller_ratings=False):
    """Check the object, array and scalar types used by the extraction schema."""
    if "$ref" in schema:
        schema = SCHEMA["$defs"][schema["$ref"].split("/")[-1]]
    if "enum" in schema and value not in schema["enum"]:
        raise RecordValidationError(f"{label} has an unsupported value", seller_index)
    types = schema["type"]
    types = (types,) if isinstance(types, str) else types
    seller_rating = inspect_seller_ratings and label in (
        f"Video.sellers[{seller_index}].rating", f"Video.sellers[{seller_index}].rating_scale"
    )
    matches = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "boolean": type(value) is bool,
        "integer": type(value) is int,
        "number": type(value) in (int, float) if seller_rating else is_number(value),
        "null": value is None,
    }
    if not any(matches[kind] for kind in types):
        raise RecordValidationError(f"{label} must be {' or '.join(types)}", seller_index)
    if isinstance(value, dict):
        properties = schema["properties"]
        for key in schema["required"]:
            if key not in value:
                raise RecordValidationError(f"{label} is missing {key}", seller_index)
        if schema.get("additionalProperties") is False and value.keys() - properties.keys():
            raise RecordValidationError(f"{label} contains unexpected fields", seller_index)
        for key, child_schema in properties.items():
            if key in value:
                validate_shape(value[key], child_schema, f"{label}.{key}", seller_index,
                               inspect_seller_ratings=inspect_seller_ratings)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            item_seller = index if label == "Video.sellers" else seller_index
            validate_shape(item, schema["items"], f"{label}[{index}]", item_seller,
                           inspect_seller_ratings=inspect_seller_ratings)


def validate_video(video):
    validate_shape(video, video_schema(video))
    for index, seller in enumerate(video["sellers"]):
        try:
            validate_seller(seller)
        except ValueError as exc:
            raise RecordValidationError(str(exc), seller_index=index) from None
    from food_discovery.extraction.observations import validate_food, foods
    if video.get("schema_version") == 2:
        for food in foods(video):
            try:
                validate_food(food)
            except ValueError as exc:
                raise RecordValidationError(str(exc)) from None
    for index, event in enumerate(video["events"]):
        try:
            validate_rating(event)
        except ValueError as exc:
            raise RecordValidationError(f"Event index {index} — {exc}") from None


def recover_seller_ratings(video, input_video):
    """Clear only invalid numeric seller pairs after the complete shape check."""
    validate_shape(video, video_schema(video), inspect_seller_ratings=True)
    sellers = list(video["sellers"])
    issues = []
    for index, seller in enumerate(sellers):
        try:
            validate_rating(seller, require_pair=True)
        except RatingPairError as exc:
            issues.append(dict(seller_index=index, seller_name=diagnostic_seller_name(seller["name"], input_video),
                               field=exc.field, reason=str(exc),
                               rejected_rating=diagnostic_number(seller["rating"]),
                               rejected_rating_scale=diagnostic_number(seller["rating_scale"])))
            sellers[index] = dict(seller, rating=None, rating_scale=None)
    candidate = dict(video, sellers=sellers) if issues else video
    if candidate.get("schema_version") == 2:
        candidate = deepcopy(candidate)
        groups = [(i, s["food_items"]) for i,s in enumerate(candidate["sellers"])]
        groups.append((None,candidate["unassigned_food_items"]))
        for seller_index, items in groups:
            for food_index, food in enumerate(items):
                kept = []
                for rating in food["ratings"]:
                    score, scale = rating["score"], rating["scale"]
                    if score >= 0 and (scale is None or scale > 0 and score <= scale):
                        kept.append(rating)
                    else:
                        issues.append(dict(seller_index=seller_index,food_index=food_index,field="food.rating",
                                           reason="Dish score outside reported scale", rejected_rating=score,
                                           rejected_rating_scale=scale))
                food["ratings"] = kept
    return candidate, issues


def diagnostic_seller_name(name, input_video):
    # Restrict diagnostics to short, title-like text already in the evidence.
    # Arbitrary model strings can contain URLs, credentials or prompt text.
    if (name and re.fullmatch(r"[^\W_][\w .&’'()-]{0,79}", name) and "_" not in name
            and not re.search(r"\w{24}", name)
            and any(name.casefold() in (input_video.get(field) or "").casefold()
                    for field in ("title", "description", "transcript"))):
        return name
    return None


def diagnostic_number(value):
    if value is None or type(value) is int or isfinite(value):
        return value
    # Use strings so warning and failure files remain valid JSON.
    return str(value)


def rating_evidence(video):
    """Preserve the seller association and multiplicity of previously valid pairs."""
    evidence = Counter()
    for seller in video.get("sellers", []):
        rating, scale = seller.get("rating"), seller.get("rating_scale")
        if is_number(rating) and is_number(scale) and scale > 0 and 0 <= rating <= scale:
            evidence[(seller.get("name"), seller.get("address"), rating, scale)] += 1
    groups = [(s.get("name"),s.get("address"),s.get("food_items",[])) for s in video.get("sellers",[])]
    groups.append((None,None,video.get("unassigned_food_items",[])))
    for seller, address, items in groups:
        for item in items:
            if isinstance(item,dict):
                for rating in item["ratings"]:
                    evidence[("food",seller,address,item["name"],rating["reviewer"],rating["label"],
                              rating["score"],rating["scale"])] += 1
    return evidence


def validate_extraction(input_videos, result, source, *, previous):
    """Return accepted videos and per-ID issues, or reject the entire unsafe response."""
    if not isinstance(result, dict) or set(result) != {"videos"} or not isinstance(result["videos"], list):
        raise BatchIntegrityError("Expected one response object containing a video list")

    expected = [video["source_id"] for video in input_videos]
    if any(not isinstance(source_id, str) or not source_id.strip() for source_id in expected):
        raise BatchIntegrityError("Input video IDs are invalid")
    expected_ids = set(expected)
    if len(expected) != len(expected_ids):
        raise BatchIntegrityError("Input video IDs are duplicated")

    indexed = {}
    counts = Counter()
    for index, video in enumerate(result["videos"]):
        source_id = video.get("source_id") if isinstance(video, dict) else None
        if not isinstance(source_id, str) or not source_id.strip():
            raise BatchIntegrityError("Response video must have a nonempty string source ID", index)
        if source_id not in expected_ids:
            raise BatchIntegrityError("Response contains a source ID outside the requested batch", index)
        if video.get("source", source) != source:
            raise BatchIntegrityError("Response source platform differs from the requested platform", index)
        indexed.setdefault(source_id, (index, video))
        counts[source_id] += 1

    accepted = []
    failures = {}
    recovered = {}
    for input_index, source_id in enumerate(expected):
        output_index = None
        seller_index = None
        issues = []
        if not counts[source_id]:
            reason = "Response is missing this requested video"
        else:
            output_index, video = indexed[source_id]
            if counts[source_id] > 1:
                reason = "Response contains duplicate outputs for this source ID"
            else:
                try:
                    candidate, issues = recover_seller_ratings(video, input_videos[input_index])
                    validate_video(candidate)
                    if issues and rating_evidence(previous.get(source_id, {})) - rating_evidence(candidate):
                        raise RecordValidationError("Rating recovery would discard a previous rating; review required")
                except RecordValidationError as exc:
                    reason = str(exc)
                    seller_index = exc.seller_index
                else:
                    accepted.append(candidate)
                    if issues:
                        recovered[source_id] = {"record_index": input_index, "response_record_index": output_index,
                                                "rating_issues": issues}
                    continue
        failures[source_id] = {"record_index": input_index, "reason": reason}
        if output_index is not None:
            failures[source_id]["response_record_index"] = output_index
        if seller_index is not None:
            failures[source_id]["seller_index"] = seller_index
        if issues:
            failures[source_id]["rating_issues"] = issues
    return accepted, failures, recovered
