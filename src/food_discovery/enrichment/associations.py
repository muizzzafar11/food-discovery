"""Persist independent provider decisions and derive the legacy seller projection."""
from datetime import UTC, datetime
import os

from .provider_registry import PROVIDER_ORDER

COMPLETE = {"matched", "probable_match", "ambiguous", "unmatched"}
STATUSES = COMPLETE | {"not_attempted", "quota_exhausted", "provider_error", "not_configured"}


def result(provider, status="not_attempted", external_id=None, candidate_ids=None, confidence=None):
    return dict(provider=provider, status=status, external_id=external_id, candidate_ids=candidate_ids or [],
                confidence=confidence, checked_at=None if status in {"not_attempted", "not_configured"}
                else datetime.now(UTC).isoformat())


def provider_decision(provider, decision):
    """Keep Foursquare identifiers transient unless the operator confirmed retention rights."""
    row = result(provider, *decision)
    if provider == "foursquare" and os.getenv("FOURSQUARE_RETAIN_IDS", "").lower() != "true":
        row.update(external_id=None, candidate_ids=[], id_retention="transient")
    return row


def active_providers():
    return tuple(p for p in PROVIDER_ORDER if p == "google_places" or os.getenv(p.upper()+"_ENABLED", "").lower() == "true")


def projection(results, active=PROVIDER_ORDER):
    """Only source-anchored decisions can resolve competing branches across providers."""
    ordered = [results[p] for p in active]
    ambiguous = next((r for r in ordered if r["status"] == "ambiguous"), None)
    linked = [r for r in ordered if r["status"] in {"matched", "probable_match"}]
    strong = [r for r in linked if r.get("confidence") == "high"]
    if ambiguous:
        return ambiguous.copy()
    if strong:
        selected = next((r for r in strong if r["external_id"]), strong[0])
        return selected.copy()
    if len(linked) > 1 or (linked and any(r["status"] == "unmatched" and r["candidate_ids"] for r in ordered)):
        # Provider IDs have independent namespaces. Keep individual IDs in provider_results.
        return dict(linked[0], status="ambiguous", external_id=None, candidate_ids=[], confidence=None)
    if linked:
        return linked[0].copy()
    for status in ("unmatched", "quota_exhausted", "provider_error", "not_attempted", "not_configured"):
        for row in ordered:
            if row["status"] == status:
                return row.copy()
    raise ValueError("Invalid provider results")


def migrate_seller(seller):
    """Copy a legacy link without re-dating it or inferring confidence. Idempotent, in memory."""
    saved = seller.get("provider_results")
    if saved is None:
        old = seller.get("enrichment")
        saved = {old["provider"]: old} if old is not None else {}
    if not isinstance(saved, dict) or saved.keys() - set(PROVIDER_ORDER):
        raise ValueError("Invalid saved provider results")
    results = {}
    for provider in PROVIDER_ORDER:
        if provider not in saved:
            results[provider] = result(provider)
            continue
        row = dict(saved[provider])
        if (row.get("provider", provider) != provider or row.get("status") not in STATUSES
                or not isinstance(row.get("candidate_ids"), list) or "checked_at" not in row
                or "external_id" not in row):
            raise ValueError(f"Invalid saved {provider} association")
        if (any(not isinstance(i, str) or not i for i in row["candidate_ids"])
                or row["external_id"] is not None and not isinstance(row["external_id"], str)
                or row.get("confidence") not in {None, "high", "medium"}
                or row["status"] in {"matched", "probable_match"} and not row["external_id"]
                   and row.get("id_retention") != "transient"):
            raise ValueError(f"Invalid saved {provider} decision metadata")
        row["provider"] = provider
        results[provider] = row
    seller["provider_results"] = results
    seller["enrichment"] = projection(results)
