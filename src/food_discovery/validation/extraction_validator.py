
from collections import Counter
from math import isfinite


def is_number(value):
    return type(value) in (int, float) and isfinite(value)


def validate_rating(item):
    rating = item["rating"]
    scale = item["rating_scale"]

    if scale is not None:
        if not is_number(scale) or scale <= 0:
            raise ValueError("Invalid rating scale")

    if rating is not None:
        if not is_number(rating):
            raise ValueError("Rating must be a number")

        if scale is None or not 0 <= rating <= scale:
            raise ValueError(f"Invalid rating: {rating}/{scale}")


def validate_seller(seller):
    validate_rating(seller)

    price = seller["price"]
    currency = seller["currency"]

    if price is not None:
        if not is_number(price) or price < 0:
            raise ValueError(f"Invalid price: {price}")

    if currency is not None:
        if (
            not isinstance(currency, str)
            or len(currency) != 3
            or not currency.isascii()
            or not currency.isalpha()
            or not currency.isupper()
        ):
            raise ValueError(f"Invalid currency: {currency}")

    if not seller["name"]:
        if (
            not seller["address"]
            and price is None
            and seller["rating"] is None
        ):
            raise ValueError("Unnamed seller has no distinguishing information")


def validate_extraction(input_videos, extracted_videos):
    expected_ids = Counter(
        video["source_id"] for video in input_videos
    )

    returned_ids = Counter(
        video["source_id"] for video in extracted_videos
    )

    if expected_ids != returned_ids:
        raise ValueError("Extracted video IDs do not match")

    if any(count != 1 for count in returned_ids.values()):
        raise ValueError("Duplicate video IDs found")

    for video in extracted_videos:
        if type(video["needs_more_information"]) is not bool:
            raise ValueError("Invalid completeness flag")

        for seller in video["sellers"]:
            validate_seller(seller)

        for event in video["events"]:
            validate_rating(event)

    print("All extracted records are valid")
