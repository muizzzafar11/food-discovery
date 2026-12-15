"""Validate extraction identity before accepting any model-produced records."""

from collections import Counter
import json
from math import isfinite
from pathlib import Path


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "extraction_schema.json"
VIDEO_SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["properties"]["videos"]["items"]


class BatchIntegrityError(ValueError):
    """The response cannot safely be associated with the requested input."""

    def __init__(self, reason, record_index=None):
        super().__init__(reason)
        self.record_index = record_index


class RecordValidationError(ValueError):
    def __init__(self, reason, seller_index=None):
        super().__init__(reason)
        self.seller_index = seller_index


def is_number(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def validate_rating(item):
    rating = item["rating"]
    scale = item["rating_scale"]

    if scale is not None and (not is_number(scale) or scale <= 0):
        raise ValueError("Invalid rating scale")

    if rating is not None:
        if not is_number(rating):
            raise ValueError("Rating must be a number")
        if scale is None or not 0 <= rating <= scale:
            raise ValueError("Rating must be within its reported scale")


def validate_seller(seller):
    validate_rating(seller)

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


def validate_shape(value, schema, label="Video", seller_index=None):
    """Check the object, array and scalar types used by the extraction schema."""
    types = schema["type"]
    types = (types,) if isinstance(types, str) else types
    matches = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "boolean": type(value) is bool,
        "number": is_number(value),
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
                validate_shape(value[key], child_schema, f"{label}.{key}", seller_index)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            item_seller = index if label == "Video.sellers" else seller_index
            validate_shape(item, schema["items"], f"{label}[{index}]", item_seller)


def validate_video(video):
    validate_shape(video, VIDEO_SCHEMA)
    for index, seller in enumerate(video["sellers"]):
        try:
            validate_seller(seller)
        except ValueError as exc:
            raise RecordValidationError(str(exc), seller_index=index) from None
    for index, event in enumerate(video["events"]):
        try:
            validate_rating(event)
        except ValueError as exc:
            raise RecordValidationError(f"Event index {index} — {exc}") from None


def validate_extraction(input_videos, result, source):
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
    for input_index, source_id in enumerate(expected):
        output_index = None
        seller_index = None
        if not counts[source_id]:
            reason = "Response is missing this requested video"
        else:
            output_index, video = indexed[source_id]
            if counts[source_id] > 1:
                reason = "Response contains duplicate outputs for this source ID"
            else:
                try:
                    validate_video(video)
                except RecordValidationError as exc:
                    reason = str(exc)
                    seller_index = exc.seller_index
                else:
                    accepted.append(video)
                    continue
        failures[source_id] = {"record_index": input_index, "reason": reason}
        if output_index is not None:
            failures[source_id]["response_record_index"] = output_index
        if seller_index is not None:
            failures[source_id]["seller_index"] = seller_index
    return accepted, failures
