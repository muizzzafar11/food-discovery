"""Sequential enrichment, checkpointed after every provider decision."""
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from food_discovery.core.api_usage import exclusive_lock, write_json_atomic, get_remaining_usage
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.enrichment.associations import COMPLETE, STATUSES, migrate_seller, projection, provider_decision, result
from food_discovery.enrichment.provider_http import PlacesError, count_requests
from food_discovery.enrichment.provider_registry import PROVIDERS, PROVIDER_ORDER, candidates, unavailable_reason
from food_discovery.enrichment.seller_enricher import build_search_query, decide_candidate, hierarchy, match_candidate

RESOLVED = Path("data/resolved/sellers.json")
ENRICHED = Path("data/enriched/sellers.json")


def identity(seller):
    return seller["name"], seller["location_id"], sorted(seller["addresses"])


def run_enrichment_pipeline(limit=None, force=False, *, seller_id=None, retry_unmatched=False, provider="auto", offline=False):
    if offline and (force or retry_unmatched or provider != "auto" or limit or seller_id):
        raise ValueError("Offline enrichment refreshes the saved projection for all sellers.")
    if force and retry_unmatched:
        raise ValueError("--force and --retry-unmatched are mutually exclusive")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("Enrichment limit must be a positive integer")
    if provider != "auto":
        if provider not in PROVIDERS:
            raise ValueError("Unknown provider")
        if reason := unavailable_reason(provider):
            raise ValueError(reason)
    with exclusive_lock(ENRICHED), count_requests() as activity:
        return enrich_current_sellers(limit, force, seller_id, retry_unmatched, provider, activity, offline)


def remote_quota_active(link):
    """Suppress another paid probe until a conservative cooldown for upstream exhaustion expires."""
    until = link.get("quota_retry_after")
    return bool(until and datetime.fromisoformat(until) > datetime.now(UTC))


def enrich_current_sellers(limit, force, seller_id, retry_unmatched, provider, activity, offline):
    data = json.loads(RESOLVED.read_text(encoding="utf-8"))
    if seller_id is not None and not any(s["seller_id"] == seller_id for s in data["sellers"]):
        raise ValueError("Unknown resolved seller ID")
    inventory = load_inventories()["master_location_inventory.json"]
    previous = {}
    saved = json.loads(ENRICHED.read_text(encoding="utf-8")) if ENRICHED.exists() else {}
    if saved:
        for old in saved["sellers"]:
            migrate_seller(old)
            previous[old["seller_id"]] = old

    from food_discovery.enrichment.associations import active_providers
    active = active_providers()
    current_ids = {s["seller_id"] for s in data["sellers"]}
    retired = dict(saved.get("retired_provider_results", {}))
    for key in previous.keys() - current_ids:
        old = previous[key]
        retired[key] = dict(name=old["name"], addresses=old["addresses"], provider_results=old["provider_results"],
                            provider_history=old.get("provider_history",[]),reason="resolver_group_absent")
    if retired:
        data["retired_provider_results"] = retired
    for seller in data["sellers"]:
        old = previous.get(seller["seller_id"])
        if old:
            if old.get("provider_history"):
                seller["provider_history"] = list(old["provider_history"])
            if identity(old) != identity(seller):
                seller.setdefault("provider_history", []).append(dict(reason="seller_identity_inputs_changed",
                                                       addresses=old["addresses"], provider_results=old["provider_results"]))
        if old and identity(old) == identity(seller):
            seller["provider_results"] = old["provider_results"]
            if sorted(old.get("seller_type_ids", [])) != sorted(seller.get("seller_type_ids", [])):
                prior_geo = seller["provider_results"]["geoapify"]
                if prior_geo.get("checked_at"):
                    seller.setdefault("provider_history", []).append(dict(reason="seller_type_inputs_changed",
                                                                         provider_results={"geoapify":prior_geo}))
                seller["provider_results"]["geoapify"] = result("geoapify")
        migrate_seller(seller)
        seller["enrichment"] = projection(seller["provider_results"], active)
    if offline:
        if data != saved:
            write_json_atomic(ENRICHED,data)
        print("Offline enrichment projection | active providers:", ", ".join(active))
        for seller in data["sellers"]:
            decision = seller["enrichment"]
            history = [h["reason"] for h in seller.get("provider_history",[])]
            print(seller["seller_id"], decision["status"], decision["provider"], decision.get("checked_at"), history)
        return data
    selected = PROVIDER_ORDER if provider == "auto" else (provider,)
    unavailable = {p: unavailable_reason(p) for p in selected}
    stopped = {p for old in previous.values() for p, link in old["provider_results"].items()
               if remote_quota_active(link)}
    write_json_atomic(ENRICHED, data)
    processed = 0
    reused = Counter()
    linked_reused = 0
    for seller in data["sellers"]:
        if seller_id and seller["seller_id"] != seller_id:
            continue
        results = seller["provider_results"]
        prior = seller["enrichment"] if provider == "auto" else results[provider]
        if retry_unmatched and prior["status"] != "unmatched":
            continue
        if provider == "auto" and prior["status"] == "matched" and prior["external_id"] and not force:
            reused[prior["provider"]] += 1
            linked_reused += 1
            continue
        if not build_search_query(seller, inventory):
            continue
        attempted = False
        for p in selected:
            link = results[p]
            retry = retry_unmatched and link["status"] == "unmatched"
            if link["status"] in COMPLETE and not (force or retry):
                reused[p] += 1
                continue
            if p in stopped:
                continue
            if unavailable[p]:
                if link["status"] in {"not_attempted", "not_configured"}:
                    results[p] = result(p, "not_configured")
                continue
            if not attempted:
                processed += 1
                attempted = True
            try:
                if get_remaining_usage(p, PROVIDERS[p]["bucket"]) < 1:
                    raise PlacesError("local_quota", f"Local cutoff reached for {p}")
                places = candidates(p, seller, inventory)
                decision = provider_decision(p, decide_candidate(seller, places, inventory))
                if link["status"] == "matched" and decision["status"] == "unmatched" and not places:
                    link["last_attempt_status"] = "unmatched"
                    link["last_attempt_at"] = decision["checked_at"]
                else:
                    if link.get("checked_at") and (link["status"],link["external_id"]) != (decision["status"],decision["external_id"]):
                        seller.setdefault("provider_history", []).append(dict(reason="changed_provider_decision",
                                                                             provider_results={p:link.copy()}))
                    results[p] = decision
            except PlacesError as exc:
                status = "quota_exhausted" if exc.kind in {"local_quota", "quota"} else "provider_error"
                if link["status"] in {"matched", "probable_match", "ambiguous"}:
                    link["last_attempt_status"] = status
                else:
                    results[p] = result(p, status)
                results[p]["last_error"] = exc.kind
                if exc.kind == "quota":
                    delay = timedelta(hours=25) if p == "geoapify" else timedelta(days=32)
                    resume = datetime.now(UTC) + delay
                    if p == "google_places":
                        local = datetime.now(ZoneInfo("America/Los_Angeles"))
                        resume = (local.replace(day=1) + timedelta(days=32)).replace(
                            day=1, hour=0, minute=0, second=0, microsecond=0)
                    results[p]["quota_retry_after"] = resume.isoformat()
                if exc.stop_run:
                    stopped.add(p)
                print(exc)
            seller["enrichment"] = projection(results, active)
            write_json_atomic(ENRICHED, data)
            if (results[p]["status"] == "matched" and results[p]["external_id"]
                    and seller["enrichment"]["status"] == "matched"):
                break
        seller["enrichment"] = projection(results, active)
        if limit is not None and processed >= limit:
            break
    write_json_atomic(ENRICHED, data)
    totals = Counter(s["enrichment"]["status"] for s in data["sellers"])
    print(f"Resolved sellers: {len(data['sellers'])}\nSellers processed: {processed}\nExisting linked sellers reused: {linked_reused}")
    print("Overall results:", ", ".join(f"{s}={totals[s]}" for s in sorted(STATUSES)))
    print("Network requests:", sum(v for (_, op), v in activity.items() if op != "units"))
    for p in PROVIDER_ORDER:
        calls = {op: n for (source, op), n in activity.items() if source == p and op != "units"}
        statuses = Counter(s["provider_results"][p]["status"] for s in data["sellers"])
        print(f"{p}: {sum(calls.values())} requests {calls}, {activity[p, 'units']} units reserved, "
              f"{reused[p]} reused, outcomes {dict(statuses)}")
    print(f"Results saved to {ENRICHED}")
    return data


def show_seller_details(seller_id, provider=None):
    """Route details by retained ID namespace, refusing unresolved projections."""
    data = json.loads(ENRICHED.read_text(encoding="utf-8"))
    seller = next((s for s in data["sellers"] if s["seller_id"] == seller_id), None)
    if seller is None:
        raise ValueError("Unknown seller ID")
    migrate_seller(seller)
    link = seller["provider_results"][provider] if provider else seller["enrichment"]
    if not link["external_id"] or link["status"] not in {"matched", "probable_match"}:
        raise ValueError("Seller has no selected place ID for this provider")
    config = PROVIDERS[link["provider"]]
    details = config["details"](link["external_id"])
    print(f"{config['attribution']} — {link['status']} ({seller.get('identity_status', 'provisional')})")
    if link["provider"] == "google_places":
        for field in ("displayName", "formattedAddress", "businessStatus", "primaryType", "types",
                      "googleMapsUri", "websiteUri", "nationalPhoneNumber", "internationalPhoneNumber",
                      "regularOpeningHours", "rating", "userRatingCount", "priceLevel", "attributions"):
            if field in details:
                print(f"{field}: {json.dumps(details[field], ensure_ascii=False)}")
    else:
        print(json.dumps(details, ensure_ascii=False))


def debug_enrichment(seller_id, provider="google_places"):
    data = json.loads(RESOLVED.read_text(encoding="utf-8"))
    seller = next((s for s in data["sellers"] if s["seller_id"] == seller_id), None)
    if seller is None:
        raise ValueError("Unknown resolved seller ID")
    inventory = load_inventories()["master_location_inventory.json"]
    query = build_search_query(seller, inventory)
    if not query:
        raise ValueError("Cannot build a search query from the seller's name and mapped location")
    print(f"Search query: {query if provider == 'google_places' else seller['name']}")
    print("Mapped search area:", ", ".join(loc["name"] for loc in hierarchy(seller, inventory)))
    print("Provider:", provider)
    if reason := unavailable_reason(provider):
        raise ValueError(reason)
    with count_requests() as counts:
        try:
            places = candidates(provider, seller, inventory)
        finally:
            print("API requests:", sum(v for (_, op), v in counts.items() if op != "units"))
            print("Quota units reserved:", counts[provider, "units"])
    diagnostics = []
    status, external_id, candidate_ids = match_candidate(seller, places, inventory, diagnostics=diagnostics)
    print(f"{PROVIDERS[provider]['attribution']} — {len(places)} candidates")
    eligible_ids = set()
    review_ids = set(candidate_ids)
    for place, report in zip(places, diagnostics, strict=True):
        print(f"\nCandidate: {place.get('name') or '(missing name)'}")
        print(f"Place ID: {place['external_id']}\nAddress: {place.get('formatted') or '(missing)'}")
        print("Address components:", json.dumps(place["address"], ensure_ascii=False))
        print(f"Normalized names: seller={report['normalized_seller_name']!r}, "
              f"candidate={report['normalized_candidate_name']!r}")
        print(f"Name match: {report['name_match']}")
        print("Address evidence type:", ", ".join(report["address_evidence_type"]))
        print("Strong address evidence:", "confirmed" if report["strong_address_evidence"] else "insufficient")
        print(f"Normalized units: seller={report['seller_units']}, candidate={report['candidate_units']}")
        for field, passed, detail in report["checks"]:
            print(f"  {'PASS' if passed else 'REJECT'} {field}: {detail}")
        checked = {field.split(" [")[0] for field, _, _ in report["checks"]}
        for field in ("country", "province", "locality", "postal code", "street number", "street name", "unit"):
            if field not in checked:
                print(f"  UNKNOWN {field}: no comparable evidence")
        if report["component_only"]:
            print("Matches one component of the extracted name, retained for ambiguity review.")
        if report["compatible"]:
            eligible_ids.add(place["external_id"])
        print("Hard conflicts:", ", ".join(report["hard_conflicts"]) or "none")
        print("Insufficient evidence:", ", ".join(report["insufficient_evidence"]) or "none")
        print("Plausible candidate:", "yes" if report["plausible"] else "no")
        print("Automatic linking eligible:", "yes" if report["compatible"] else "no")
        if place["external_id"] == external_id:
            selection = "linked"
        elif place["external_id"] in review_ids:
            selection = "retained for review"
        else:
            selection = "excluded"
        print("Final candidate selection:", selection)
    plausible_ids = {place["external_id"] for place, report in zip(places, diagnostics, strict=True)
                     if report["plausible"]}
    print(f"Returned candidates: {len(places)}")
    print(f"Plausible candidates: {len(plausible_ids)}")
    print(f"Automatically eligible candidates: {len(eligible_ids)}")
    print("Final match:", status, *([external_id] if external_id else candidate_ids))
