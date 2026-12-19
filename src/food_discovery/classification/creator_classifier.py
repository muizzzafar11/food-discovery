"""Conservative suggestions from existing public and extracted evidence."""

import re

from food_discovery.mapping.inventory_mapper import normalize

REVIEW = re.compile(r"\b(?:reviews?|reviewed|reviewer|recommends?|recommended|rates?|rated|ranks?|ranked)\b", re.I)
PROMOTION = re.compile(r"\b(?:sponsored|paid partnership|advertises?|promotes?)\b", re.I)
ORDERING = re.compile(r"\b(?:order from us|our menu|order our|visit our restaurant)\b", re.I)
SELF_TYPES = {
    "restaurant": r"\b(?:we are|we're) (?:an? |your local )?restaurant\b",
    "home_seller": r"\b(?:i run|we run|we are|i own) (?:an? )?home(?:-based)? (?:bakery|food business)\b",
    "food_media": r"\b(?:we are|we're) (?:an? )?(?:food publication|food magazine)\b",
    "lifestyle_creator": r"\b(?:i am|i'm) (?:a )?lifestyle creator\b",
}
SELF_TYPES = {kind: re.compile(pattern, re.I) for kind, pattern in SELF_TYPES.items()}


def classify_creator(reviews, names, public_text=(), seller_assignments=None):
    reviewed = 0
    businesses = set()
    resolved_names = {}
    seller_assignments = seller_assignments or {}
    promoted = set()
    account_names = {" ".join(name.casefold().split()) for name in names}
    for row_number, row in enumerate(reviews):
        for index, seller in enumerate(row.get("sellers", [])):
            if seller.get("name") and (seller_id := seller_assignments.get((row_number, index))):
                resolved_names.setdefault(normalize(seller["name"]), set()).add(seller_id)
    for row_number, row in enumerate(reviews):
        summary = row.get("summary") or ""
        mentions = row.get("sellers", [])
        if PROMOTION.search(summary):
            promoted.update(seller["name"].casefold().strip() for seller in mentions if seller.get("name"))
            continue
        is_review = bool(REVIEW.search(summary))
        evidence = [(index, seller) for index, seller in enumerate(mentions) if is_review or (
            type(seller.get("rating")) in (int, float) and type(seller.get("rating_scale")) in (int, float)
        )]
        if is_review or evidence:
            reviewed += 1
        for index, seller in evidence:
            if not seller.get("name") or not (name := normalize(seller["name"])):
                continue
            aliases = resolved_names.get(name, set())
            if seller_id := seller_assignments.get((row_number, index)):
                businesses.add(("resolved", seller_id))
            elif len(aliases) == 1:
                businesses.add(("resolved", next(iter(aliases))))
            elif not aliases:
                businesses.add(("reported", name))

    suggestions = {kind: ["Explicit public self-description"] for kind, pattern in SELF_TYPES.items()
                   if any(pattern.search(description) for description in public_text)}
    if reviewed >= 2 and len(businesses) >= 2:
        suggestions["food_influencer"] = [f"{reviewed} review or recommendation records",
                                         f"{len(businesses)} distinct named businesses in that evidence"]
    if promoted & account_names and sum(bool(ORDERING.search(text)) for text in public_text) >= 2:
        suggestions.setdefault("restaurant", []).append("Repeated first-person ordering language and matching business name")
    if len(suggestions) == 1:
        kind, evidence = next(iter(suggestions.items()))
        return kind, evidence, reviewed
    if suggestions:
        return "unknown", ["Conflicting signals: " + ", ".join(sorted(suggestions))], reviewed
    evidence = []
    if reviewed:
        evidence.append(f"{reviewed} review or recommendation records; independent review evidence below threshold")
    if promoted:
        evidence.append("Promotional evidence does not establish account ownership")
    return "unknown", evidence or ["Insufficient public evidence"], reviewed
