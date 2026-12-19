"""Apify REST client and shared, locked monetary reservation ledger."""
import json
import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, localcontext
from pathlib import Path
from time import sleep
from uuid import uuid4

import httpx

from food_discovery.collectors.social_config import (
    INSTAGRAM_CREATOR_ACTORS, INSTAGRAM_GENERAL_ACTOR, INSTAGRAM_REEL_ACTOR, enabled, source_provider,
)
from food_discovery.core.api_usage import exclusive_lock, write_json_atomic, unique_keys

LEDGER = Path("data/usage/apify.json")
API = "https://api.apify.com/v2"
TERMINAL = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
TRANSITIONAL = {"READY", "RUNNING", "TIMING-OUT", "ABORTING"}
INSTAGRAM_HASHTAG_ACTOR = "apify/instagram-hashtag-scraper"
TIKTOK_ACTOR = "clockworks/tiktok-scraper"
RESULT_EVENTS = {INSTAGRAM_HASHTAG_ACTOR: "result", INSTAGRAM_REEL_ACTOR: "reel",
                 INSTAGRAM_GENERAL_ACTOR: "result", TIKTOK_ACTOR: "result"}
OPTIONAL_EVENTS = {
    INSTAGRAM_REEL_ACTOR: {
        "shares-count": {"includeSharesCount": False},
        "transcript": {"includeTranscript": False},
        "video-download": {"includeDownloadedVideo": False},
    },
    TIKTOK_ACTOR: {
        "filter-applied": {"oldestPostDateUnified": None, "newestPostDate": None,
                           "videoSearchDateFilter": "ALL_TIME"},
        "popularity-filter-applied": {"mostDiggs": None, "leastDiggs": None},
        "follower-dataset-item": {"maxFollowersPerProfile": 0, "maxFollowingPerProfile": 0},
        "mobile-filter-sorting-applied": {"videoSearchSorting": "MOST_RELEVANT"},
        "video-download": {"shouldDownloadVideos": False},
        "comment-dataset-item": {"commentsPerPost": 0, "topLevelCommentsPerPost": 0, "maxRepliesPerComment": 0},
        "scrape-as-in-country": {"proxyCountryCode": "None"},
        "transcription-minute": {"downloadSubtitlesOptions": "NEVER_DOWNLOAD_SUBTITLES"},
        "ai-video-description": {"aiVideoDescription": False},
        "ai-video-summary": {"aiVideoSummary": False},
    },
}
MONEY_PRECISION = Decimal("0.000000000001")


class BudgetUnavailable(ValueError):
    """A verified affordability failure before any chargeable POST."""


def amount(value):
    try:
        if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
            raise ValueError
        number = Decimal(value)
        if not number.is_finite() or number < 0 or number.adjusted() > 12 or number.as_tuple().exponent < -12:
            raise ValueError
        return number
    except (InvalidOperation, ValueError):
        raise ValueError("Expected a finite nonnegative decimal amount (up to 12 decimal places)") from None


def settings():
    budget = amount(os.getenv("APIFY_MONTHLY_LIMIT_USD", "5.00"))
    cap = amount(os.getenv("APIFY_MAX_RUN_COST_USD", "0.25"))
    warning = amount(os.getenv("APIFY_WARNING_PERCENT", "80"))
    if not 0 < warning <= 100:
        raise ValueError("APIFY_WARNING_PERCENT must be greater than zero and at most 100")
    return budget, cap, warning


def credentials():
    if not enabled("APIFY_ENABLED"):
        raise ValueError("Apify disabled")
    token = os.getenv("APIFY_API_TOKEN", "").strip()
    if not token:
        raise ValueError("Set APIFY_API_TOKEN to access Apify")
    return {"Authorization": f"Bearer {token}"}


def request(method, path, operation, *, params=None, payload=None):
    headers = credentials()
    try:
        if method == "GET":
            response = httpx.get(API + path, headers=headers, params=params,
                                 timeout=10, follow_redirects=False)
        else:
            response = httpx.post(API + path, headers=headers, params=params, json=payload,
                                  timeout=10, follow_redirects=False)
    except (httpx.RequestError, UnicodeError):
        raise ValueError(f"Apify {operation} unavailable: network error or timeout") from None
    if response.status_code in (401, 403):
        raise ValueError(f"Apify {operation} rejected token access (HTTP {response.status_code})")
    if response.status_code != (200 if method == "GET" else 201):
        raise ValueError(f"Apify {operation} unavailable (HTTP {response.status_code})")
    return response


def decode(response, operation, *, exact_money=True):
    try:
        options = {"parse_float": Decimal} if exact_money else {}
        return response.json(**options)
    except (ValueError, RecursionError):
        raise ValueError(f"Apify {operation} returned invalid JSON") from None


def field(parent, name, path):
    if not isinstance(parent, dict):
        raise ValueError(f"{path} must be an object")
    path = f"{path}.{name}"
    if name not in parent:
        raise ValueError(f"{path} is missing")
    if parent[name] is None:
        raise ValueError(f"{path} is null")
    return parent[name]


def object_data(response, operation):
    data = field(decode(response, operation), "data", "Apify response")
    if not isinstance(data, dict):
        raise ValueError(f"Apify {operation} data must be an object")
    return data


def utc_datetime(value, path):
    try:
        if not isinstance(value, str) or "T" not in value:
            raise ValueError
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is None:
            raise ValueError
        return timestamp.astimezone(UTC)
    except (ValueError, OverflowError):
        raise ValueError(f"{path} must be an ISO-8601 datetime with a UTC offset") from None


def cycle_expired(now, end):
    # The limits API expresses the last billable millisecond as 23:59:59.999Z.
    if end.microsecond == 999000:
        now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    return now > end


def provider_decimal(value):
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        raise ValueError("expected a nonnegative decimal")
    try:
        number = Decimal(value)
        if not number.is_finite() or number < 0 or number.adjusted() > 12:
            raise ValueError("expected a finite, nonnegative decimal in range")
        return number
    except InvalidOperation:
        raise ValueError("expected a finite, nonnegative decimal in range") from None


def provider_amount(value, rounding):
    number = provider_decimal(value)
    if number.as_tuple().exponent < -12:
        return number.quantize(MONEY_PRECISION, rounding=rounding)
    return number


def account_usage():
    data = object_data(request("GET", "/users/me/limits", "account limits"), "account limits")
    cycle = field(data, "monthlyUsageCycle", "data")
    cycle_path = "data.monthlyUsageCycle"
    start, end = (utc_datetime(field(cycle, k, cycle_path), f"{cycle_path}.{k}")
                  for k in ("startAt", "endAt"))
    now = datetime.now(UTC)
    if start >= end:
        raise ValueError(f"{cycle_path}.endAt must follow startAt")
    if now < start:
        raise ValueError(f"Apify billing cycle has not started (start {start.isoformat()}, checked {now.isoformat()})")
    if cycle_expired(now, end):
        raise ValueError(f"Apify billing cycle has ended (end {end.isoformat()}, checked {now.isoformat()})")
    snapshot = dict(start=start.isoformat(), end=end.isoformat(), synced=now.isoformat())
    for section, name, key, rounding in (
        ("limits", "maxMonthlyUsageUsd", "limit", ROUND_FLOOR),
        ("current", "monthlyUsageUsd", "usage", ROUND_CEILING),
    ):
        path = f"data.{section}"
        value = field(field(data, section, "data"), name, path)
        try:
            snapshot[key] = str(provider_amount(value, rounding))
        except ValueError as exc:
            raise ValueError(f"{path}.{name}: {exc}") from None
    return snapshot


def latest_snapshot(ledger):
    return max(ledger["cycles"].values(),
               key=lambda row: utc_datetime(row["start"], "cached cycle start"), default=None)


def verify_snapshot(ledger):
    snapshot = account_usage()
    previous = latest_snapshot(ledger)
    if previous and utc_datetime(snapshot["start"], "cycle start") < utc_datetime(previous["start"], "cached cycle start"):
        raise ValueError("Apify returned a billing cycle older than the last verified cycle")
    return snapshot


def event_counts(value):
    if not isinstance(value, dict) or any(type(count) is not int or count < 0 for count in value.values()):
        return None
    return value


def accounting_issue(row, cycle, data):
    """Return the reason a terminal run cannot yet be attributed to its original bill."""
    if row["charge"] is None:
        return "Local ledger has no confirmed charge"
    if data.get("status") != row["status"] or row["status"] not in TERMINAL:
        return "Provider run is unfinished or status differs from the local ledger"
    pricing = data.get("pricingInfo")
    if not isinstance(pricing, dict) or pricing.get("pricingModel") != "PAY_PER_EVENT":
        return "Unsupported or missing run billing model"
    try:
        finished = utc_datetime(data.get("finishedAt"), "Actor run finishedAt")
        reserved = utc_datetime(row["timestamp"], "reservation timestamp")
        start = utc_datetime(cycle["start"], "cycle start")
        end = utc_datetime(cycle["end"], "cycle end")
    except (KeyError, ValueError):
        return "Missing or invalid run or billing cycle timestamp"
    if not start <= reserved <= finished or cycle_expired(finished, end):
        return "Run finished outside the recorded reservation and billing cycle"

    charged = event_counts(data.get("chargedEventCounts"))
    accounted = event_counts(data.get("accountedChargedEventCounts"))
    costs = data.get("eventUsage")
    if charged is None or accounted is None or not isinstance(costs, dict):
        return "Missing or invalid chargedEventCounts, accountedChargedEventCounts, or eventUsage"
    billable = {name: count for name, count in charged.items() if count}
    posted = {name: count for name, count in accounted.items() if count}
    if billable != posted:
        return "Partial or inconsistent event accounting (positive event counts differ)"
    if not billable or not billable.keys() <= costs.keys():
        return "Missing event cost evidence for a positive charge"
    try:
        values = {name: provider_decimal(event["eventTotalUsd"]) for name, event in costs.items()}
        if any(value and name not in billable for name, value in values.items()):
            return "Nonzero event cost without a positive charged event count"
        # Sum provider decimals before applying the same upward ledger precision
        # used to confirm usageTotalUsd. Rounding lines individually can overstate the bill.
        with localcontext() as context:
            context.prec = 40
            context.rounding = ROUND_CEILING
            total = provider_amount(sum(values.values(), Decimal(0)), ROUND_CEILING)
        reported = provider_amount(data["usageTotalUsd"], ROUND_CEILING)
        local = amount(row["charge"])
    except (KeyError, TypeError, ValueError):
        return "Missing or invalid event or run charge amount"
    if total != reported or reported != local:
        return f"Monetary discrepancy (events USD {total}, run USD {reported}, ledger USD {local})"
    return None


def sync_accounting(ledger, *, observed_runs=None):
    """Keep uncertain holds and read account usage again after any run-level billing proof."""
    snapshot = verify_snapshot(ledger)
    accounted = []
    for row in ledger["runs"].values():
        if row["posted"] or row["charge"] is None or not row.get("actor_id"):
            continue
        if not amount(row["charge"]):
            continue
        try:
            run_id = row["run_id"]
            run = observed_runs[run_id] if observed_runs and run_id in observed_runs else get_run(run_id, row["actor_id"])
        except ValueError:
            continue
        if accounting_issue(row, ledger["cycles"][row["cycle"]], run) is None:
            accounted.append(row)
    if accounted:
        refreshed = verify_snapshot(ledger)
        if utc_datetime(refreshed["start"], "cycle start") < utc_datetime(snapshot["start"], "cycle start"):
            raise ValueError("Apify billing cycle regressed while reconciling")
        snapshot = refreshed
    current = snapshot["start"]
    posted = sum(amount(row["charge"]) for row in ledger["runs"].values()
                 if row["posted"] and row["cycle"] == current)
    current_holds = sum(amount(row["charge"]) for row in accounted if row["cycle"] == current)
    for row in accounted:
        # A delayed aggregate cannot release the hold even after event accounting.
        if row["cycle"] != current or amount(snapshot["usage"]) >= posted + current_holds:
            row["posted"] = True
    return snapshot


def load():
    if not LEDGER.exists():
        return {"runs": {}, "cycles": {}}
    try:
        ledger = json.loads(LEDGER.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        raise ValueError("Invalid Apify budget ledger JSON; check the file before collecting") from None
    if not isinstance(ledger, dict) or not all(isinstance(ledger.get(k), dict) for k in ("runs", "cycles")):
        raise ValueError("Invalid Apify ledger")
    for cycle, snapshot in ledger["cycles"].items():
        start, end, synced = (utc_datetime(field(snapshot, key, "cached cycle"), f"cached cycle.{key}")
                              for key in ("start", "end", "synced"))
        if cycle != snapshot["start"]:
            raise ValueError("Apify cached cycle key does not match its start")
        if not start < end or synced < start or cycle_expired(synced, end):
            raise ValueError("Apify cached cycle dates do not contain the synchronization time")
        for key in ("usage", "limit"):
            try:
                amount(field(snapshot, key, "cached cycle"))
            except ValueError as exc:
                raise ValueError(f"Invalid Apify cached cycle {key}: {exc}") from None
    for row in ledger["runs"].values():
        try:
            if (row["cycle"] not in ledger["cycles"] or row["provider"] != "apify"
                    or type(row["posted"]) is not bool or row["posted"] and row["charge"] is None):
                raise ValueError
            amount(row["reserved"])
            if row["charge"] is not None:
                if row["status"] not in TERMINAL or not row["run_id"]:
                    raise ValueError
                amount(row["charge"])
        except (KeyError, ValueError, TypeError):
            raise ValueError("Invalid Apify run reservation or settlement in the budget ledger") from None
    return ledger


def balance(ledger, snapshot):
    budget, cap, warning = settings()
    limit = min(budget, amount(snapshot["limit"]))
    pending = Decimal(0)
    unposted = Decimal(0)
    posted = Decimal(0)
    for row in ledger["runs"].values():
        if row["charge"] is None:
            pending += amount(row["reserved"])
        elif not row["posted"]:
            unposted += amount(row["charge"])
        elif row["cycle"] == snapshot["start"]:
            posted += amount(row["charge"])
    used = max(amount(snapshot["usage"]), posted) + unposted + pending
    available = max(Decimal(0), limit - used)
    return dict(limit=limit, pending=pending, unposted=unposted, used=used, available=available,
                maximum=min(cap, available), percent=100 * used / limit if limit else Decimal(100),
                warning=warning)


def creator_reservation_selector(row):
    inputs = row.get("input")
    key = {INSTAGRAM_REEL_ACTOR: "username", INSTAGRAM_GENERAL_ACTOR: "directUrls",
           TIKTOK_ACTOR: "profiles"}.get(row.get("actor"))
    selectors = inputs.get(key) if key and isinstance(inputs, dict) else None
    if isinstance(selectors, list) and len(selectors) == 1 and isinstance(selectors[0], str):
        return selectors[0]
    return None


def creator_reservation_id(row):
    """Older creator reservations only bound a numeric account ID in their Actor input."""
    identifier = row.get("creator_id") or creator_reservation_selector(row)
    if isinstance(identifier, str) and re.fullmatch(r"[0-9]+", identifier) and identifier.strip("0"):
        return identifier
    return None


def reserve_run(source, actor, pricing_model, minimum_charge, *, actor_id=None, actor_input=None,
                creator_id=None, monitoring=False):
    """Reserve once before dispatch. Caller supplies verified pricing and mandatory startup charge."""
    if source_provider(source) != "apify" or not actor or pricing_model != "PAY_PER_EVENT":
        raise ValueError("Only reviewed pay-per-event Apify Actors can be bounded")
    minimum = amount(minimum_charge)
    with exclusive_lock(LEDGER):
        ledger = load()
        if actor_input is not None:
            for key, row in ledger["runs"].items():
                same_input = row["actor"] == actor and row.get("input") == actor_input
                same_creator = (creator_id is not None and creator_reservation_id(row) == creator_id
                                and (row["actor"] == actor or
                                     (source == "instagram" and row["actor"] in INSTAGRAM_CREATOR_ACTORS
                                      and actor in INSTAGRAM_CREATOR_ACTORS)))
                if row["source"] == source and not row.get("collected") and (same_input or same_creator):
                    raise ValueError(f"Collection already pending. Recover with --resume {key}")
        snapshot = sync_accounting(ledger)
        funds = balance(ledger, snapshot)
        cap = funds["maximum"]
        print_warning(funds, snapshot)
        if not cap or cap < minimum:
            ledger["cycles"][snapshot["start"]] = snapshot
            write_json_atomic(LEDGER, ledger)
            raise BudgetUnavailable(f"Insufficient budget for a safely bounded run (permitted USD {money(cap)}, Actor minimum USD {money(minimum)})")
        if cycle_expired(datetime.now(UTC), datetime.fromisoformat(snapshot["end"])):
            raise ValueError("Billing cycle expired before reservation")
        key = str(uuid4())
        ledger["cycles"][snapshot["start"]] = snapshot
        ledger["runs"][key] = dict(provider="apify", source=source, actor=actor, run_id=None,
                                   cycle=snapshot["start"], reserved=str(cap), charge=None, results=None,
                                   status="reserved", timestamp=snapshot["synced"], posted=False)
        if actor_input is not None:
            ledger["runs"][key].update(actor_id=actor_id, input=actor_input, collected=False)
        if creator_id is not None:
            ledger["runs"][key]["creator_id"] = creator_id
        if monitoring:
            ledger["runs"][key]["monitoring"] = True
        write_json_atomic(LEDGER, ledger)
        return key, {"maxTotalChargeUsd": format(cap, "f")}


def reconcile(key, *, status, run_id=None, charge=None, results=None, posted=False, collected=False):
    """Record an ambiguous dispatch or final bill. Mark posted only with independent billing evidence."""
    if status not in TERMINAL | {"running", "unknown"}:
        raise ValueError("Unknown run status")
    if charge is not None and (status in {"running", "unknown"} or not run_id):
        raise ValueError("Confirmed charges require a terminal identified run")
    if type(posted) is not bool or (posted and charge is None):
        raise ValueError("Invalid posting confirmation")
    if results is not None and (type(results) is not int or results < 0):
        raise ValueError("Invalid settlement")
    with exclusive_lock(LEDGER):
        ledger = load()
        row = ledger["runs"][key]
        if run_id and any(k != key and r["run_id"] == run_id for k, r in ledger["runs"].items()):
            raise ValueError("Run already assigned")
        if row["run_id"] and run_id and row["run_id"] != run_id:
            raise ValueError("Run identifier changed")
        actual = None if charge is None else amount(charge)
        if row["charge"] is not None and (amount(row["charge"]) != actual or row["status"] != status):
            raise ValueError("Conflicting final settlement")
        row.update(run_id=run_id or row["run_id"], status=status, charge=str(actual) if actual is not None else None,
                   results=results if results is not None else row["results"], posted=row["posted"] or posted)
        if collected:
            row["collected"] = True
        write_json_atomic(LEDGER, ledger)


def print_warning(funds, snapshot):
    if not funds["available"]:
        print("APIFY MONTHLY BUDGET EXHAUSTED")
        print("Affected Apify sources: Instagram and TikTok.")
    if funds["percent"] >= funds["warning"]:
        print(f"Budget warning: {funds['percent']:.2f}% used, USD {funds['used']} of {funds['limit']}, "
              f"remaining USD {funds['available']}. Current billing cycle ends {snapshot['end']}.")


def money(value):
    return format(Decimal(value), "f")


def print_snapshot(ledger, snapshot, *, stale):
    funds = balance(ledger, snapshot)
    print(f"Billing cycle {snapshot['start']} through {snapshot['end']}; last sync {snapshot['synced']}")
    print(f"Provider limit USD {money(snapshot['limit'])}; account usage USD {money(snapshot['usage'])}")
    label = "cached available" if stale else "available"
    print(f"Effective limit USD {money(funds['limit'])}; pending USD {money(funds['pending'])}; "
          f"unposted USD {money(funds['unposted'])}; {label} USD {money(funds['available'])}; "
          f"usage {funds['percent']:.2f}%; permitted run USD {0 if stale else money(funds['maximum'])}")
    print("Unposted amounts are confirmed charges held conservatively pending run-level billing evidence.")
    carry = [row for row in ledger["runs"].values()
             if row["cycle"] != snapshot["start"] and not row["posted"]
             and (row["charge"] is None or amount(row["charge"]))]
    if carry:
        print(f"Previous-cycle holds: {len(carry)} unresolved or unverified settlements.")
    for source in ("instagram", "tiktok"):
        rows = [r for r in ledger["runs"].values() if r["cycle"] == snapshot["start"] and r["source"] == source]
        charges = sum(amount(r["charge"]) for r in rows if r["charge"] is not None)
        print(f"{source}: {sum(bool(r['run_id']) for r in rows)} identified runs, "
              f"{sum(r['results'] or 0 for r in rows)} reported results, USD {money(charges)} confirmed")
    print_warning(funds, snapshot)


def report(*, cached_only=False):
    budget, cap, threshold = settings()
    print("Apify:", "enabled" if enabled("APIFY_ENABLED") else "disabled",
          "| token:", "configured" if os.getenv("APIFY_API_TOKEN", "").strip() else "missing")
    print(f"Application budget USD {budget}; run cap USD {cap}; warning threshold {threshold}%")
    if cached_only:
        ledger = load()
        snapshot = latest_snapshot(ledger)
        print("STALE cached usage (offline preview; chargeable runs blocked)")
        if snapshot:
            print_snapshot(ledger, snapshot, stale=True)
        else:
            print("No cached usage available.")
        return 0
    with exclusive_lock(LEDGER):
        ledger = load()
        try:
            snapshot = sync_accounting(ledger)
        except ValueError as exc:
            print(f"{exc}. Chargeable runs blocked.")
            snapshot = latest_snapshot(ledger)
            if snapshot is None:
                print("No cached usage available.")
                return 1
            print("STALE cached usage")
            print_snapshot(ledger, snapshot, stale=True)
            return 1
        ledger["cycles"][snapshot["start"]] = snapshot
        write_json_atomic(LEDGER, ledger)
        print_snapshot(ledger, snapshot, stale=False)
        return 0


def resource_id(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]+", value):
        raise ValueError(f"Invalid Apify {label}")
    return value


def event_price(event):
    if event.get("eventPriceUsd") is not None:
        return provider_amount(event["eventPriceUsd"], ROUND_CEILING)
    tiers = event["eventTieredPricingUsd"]
    return max(provider_amount(tier["tieredEventPriceUsd"], ROUND_CEILING)
               for tier in tiers.values())


def event_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) is not None


def active_actor_pricing(actor):
    if actor not in RESULT_EVENTS:
        raise ValueError("Unknown or unreviewed Apify Actor")
    data = object_data(request("GET", f"/actors/{actor.replace('/', '~')}", "Actor metadata"), "Actor metadata")
    history = data.get("pricingInfos")
    if not isinstance(history, list) or not history:
        raise ValueError("Missing Actor pricing history")
    now = datetime.now(UTC)
    dated = [(utc_datetime(field(row, "startedAt", "pricingInfos"), "pricingInfos.startedAt"), row)
             for row in history]
    active_since = max((start for start, _ in dated if start <= now), default=None)
    active = [row for start, row in dated if start == active_since]
    if len(active) != 1:
        raise ValueError("No unique effective Actor pricing version")
    return data, active[0]


def event_roles(actor, events, actor_input):
    roles = {}
    options = OPTIONAL_EVENTS.get(actor, {})
    for name in events:
        if name == RESULT_EVENTS[actor]:
            roles[name] = "result"
        elif name == "apify-actor-start" or name == "actor-start" and actor in (INSTAGRAM_REEL_ACTOR, TIKTOK_ACTOR):
            roles[name] = "startup"
        elif name not in options:
            roles[name] = "unexpected"
        elif actor_input is None:
            roles[name] = "optional input unverified"
        else:
            disabled = all(
                type(actor_input.get(key, off)) is type(off) and actor_input.get(key, off) == off
                and (key in actor_input or actor != INSTAGRAM_REEL_ACTOR and type(off) is not int)
                for key, off in options[name].items()
            )
            roles[name] = "optional disabled" if disabled else "optional enabled or unverified"
    return roles


def pricing_minimum(actor, data, pricing, actor_input):
    if actor == INSTAGRAM_GENERAL_ACTOR:
        if (not isinstance(actor_input, dict) or actor_input.keys() != {"directUrls", "resultsType", "resultsLimit"}
                or actor_input["resultsType"] != "reels" or type(actor_input["resultsLimit"]) is not int
                or not 1 <= actor_input["resultsLimit"] <= 50):
            raise ValueError("Instagram Scraper pricing is reviewed only for bounded profile Reel input")
        url = creator_reservation_selector({"actor": actor, "input": actor_input})
        if not url or not re.fullmatch(r"https://www\.instagram\.com/[a-z0-9_.]{1,30}/", url):
            raise ValueError("Instagram Scraper requires one canonical public profile URL")
    if pricing.get("pricingModel") != "PAY_PER_EVENT":
        raise ValueError("current pricing model must be PAY_PER_EVENT")
    platform_costs = pricing.get("isPPEPlatformUsagePaidByUser")
    if platform_costs is not None and platform_costs is not False:
        raise ValueError("platform costs must be included")
    events = pricing["pricingPerEvent"]["actorChargeEvents"]
    if not isinstance(events, dict) or any(not event_id(name) for name in events):
        raise ValueError("invalid event identifiers in Actor pricing")
    roles = event_roles(actor, events, actor_input)
    unknown = sorted(name for name, role in roles.items() if role == "unexpected")
    if unknown:
        raise ValueError("unexpected charge events: " + ", ".join(unknown))
    primary = [name for name, event in events.items() if event.get("isPrimaryEvent") is True]
    if primary != [RESULT_EVENTS[actor]]:
        raise ValueError(f"expected exactly one primary result event ({RESULT_EVENTS[actor]})")
    unsafe = sorted(name for name, role in roles.items() if role.startswith("optional") and role != "optional disabled")
    if unsafe:
        raise ValueError("paid add-ons enabled or disabled state unverified: " + ", ".join(unsafe))

    prices = {name: event_price(event) for name, event in events.items()}
    startup = prices.get("actor-start", Decimal(0))
    if "apify-actor-start" in prices:
        memory = data["defaultRunOptions"]["memoryMbytes"]
        if type(memory) is not int or memory < 128:
            raise ValueError("invalid Actor startup memory")
        startup += prices["apify-actor-start"] * ((memory + 1023) // 1024)
    minimum = pricing.get("minimalMaxTotalChargeUsd")
    return max(startup, provider_amount(0 if minimum is None else minimum, ROUND_CEILING))


def verify_actor_pricing(actor, actor_input=None):
    """Check effective pricing and the exact input before holding funds or dispatching."""
    data, pricing = active_actor_pricing(actor)
    try:
        actor_id = resource_id(data.get("id"), "Actor ID")
        return actor_id, pricing_minimum(actor, data, pricing, actor_input)
    except (AttributeError, KeyError, TypeError):
        raise ValueError("Cannot verify Apify Actor pricing metadata. Chargeable run blocked") from None
    except ValueError as exc:
        raise ValueError(f"Cannot verify Apify Actor pricing ({exc}). Chargeable run blocked") from None


def start_run(source, actor, actor_input, *, creator_id=None, monitoring=False):
    if source_provider(source) != "apify":
        raise ValueError("Apify must be selected for collection")
    actor_id, minimum = verify_actor_pricing(actor, actor_input)
    key, params = reserve_run(source, actor, "PAY_PER_EVENT", minimum,
                              actor_id=actor_id, actor_input=actor_input, creator_id=creator_id, monitoring=monitoring)
    print(f"Apify reservation {key}; reserved USD {params['maxTotalChargeUsd']}", flush=True)
    params.update(timeout=180, restartOnError="false", forcePermissionLevel="LIMITED_PERMISSIONS")
    try:
        data = object_data(request("POST", f"/actors/{actor_id}/runs", "Actor creation",
                                   params=params, payload=actor_input), "Actor creation")
        run_id = resource_id(data.get("id"), "Actor run ID")
    except ValueError as exc:
        reconcile(key, status="unknown")
        raise ValueError(f"{exc}. Run creation unverified; hold retained. Find the original run in "
                         f"Apify Console and use --resume {key} --run-id RUN_ID") from None
    print(f"Apify Actor run {run_id}", flush=True)
    reconcile(key, status="running", run_id=run_id)
    return key


def get_run(run_id, actor_id):
    run_id = resource_id(run_id, "Actor run ID")
    data = object_data(request("GET", f"/actor-runs/{run_id}", "Actor run"), "Actor run")
    if data.get("id") != run_id or data.get("actId") != actor_id:
        raise ValueError("Apify Actor run identity mismatch")
    return data


def recover_run_id(key, row, run_id):
    """Match a Console run to an ambiguous dispatch before binding its ID."""
    data = get_run(run_id, row["actor_id"])
    started = utc_datetime(data.get("startedAt"), "Actor run startedAt")
    reserved = utc_datetime(row["timestamp"], "reservation timestamp")
    if not reserved - timedelta(seconds=1) <= started <= reserved + timedelta(minutes=5):
        raise ValueError("Apify run started outside the reservation's dispatch window")
    options = field(data, "options", "Actor run")
    if (amount(field(options, "maxTotalChargeUsd", "Actor run options")) != amount(row["reserved"])
            or options.get("isMaxTotalChargeUsdSetByUser") is not True):
        raise ValueError("Apify run spending cap does not match the reservation")
    store = resource_id(data.get("defaultKeyValueStoreId"), "run input store ID")
    response = request("GET", f"/key-value-stores/{store}/records/INPUT", "Actor run input")
    if decode(response, "Actor run input") != row["input"]:
        raise ValueError("Apify run input does not match the reservation")
    reconcile(key, status="running", run_id=run_id)


def poll_run(run_id, actor_id):
    for attempt in range(40):
        data = get_run(run_id, actor_id)
        status = data.get("status")
        if isinstance(status, str) and status in TERMINAL:
            return data
        if not isinstance(status, str) or status not in TRANSITIONAL:
            raise ValueError("Apify returned an unrecognized Actor run status")
        if attempt < 39:
            sleep(5)
    raise ValueError("Apify local polling timed out")


def dataset_items(dataset_id, *, omit=None, max_items=None):
    dataset_id = resource_id(dataset_id, "dataset ID")
    rows = []
    expected_total = None
    for _ in range(1000):
        params = {"format": "json", "offset": len(rows), "limit": min(100, max_items or 100)}
        if omit:
            params["omit"] = ",".join(omit)
        response = request("GET", f"/datasets/{dataset_id}/items", "dataset items", params=params)
        page = decode(response, "dataset items", exact_money=False)
        try:
            total = int(response.headers["X-Apify-Pagination-Total"])
            offset = int(response.headers["X-Apify-Pagination-Offset"])
            count = int(response.headers["X-Apify-Pagination-Count"])
        except (KeyError, ValueError):
            raise ValueError("Apify dataset pagination headers missing or invalid") from None
        if not isinstance(page, list) or offset != len(rows) or count != len(page) or offset + count > total:
            raise ValueError("Apify dataset pagination does not match the returned records")
        if max_items is not None and total > max_items:
            raise ValueError("Apify dataset exceeded the requested creator result window")
        if expected_total is not None and total != expected_total:
            raise ValueError("Apify dataset size changed during retrieval")
        expected_total = total
        rows.extend(page)
        if len(rows) == total:
            return rows
        if not page:
            break
    raise ValueError("Apify dataset retrieval did not reach the end of results")


def finish_run(key, source, actor, *, run_id=None, omit=None, max_items=None):
    row = load()["runs"].get(key)
    if not row or row["source"] != source or row["actor"] != actor or not row.get("input"):
        raise ValueError("Unknown collection reservation")
    if row["run_id"]:
        if run_id and run_id != row["run_id"]:
            raise ValueError("Run ID does not match the reservation")
        run_id = row["run_id"]
    elif run_id:
        recover_run_id(key, row, run_id)
    else:
        raise ValueError("Run ID unverified. Find the original run in Apify Console and supply --run-id")
    final = poll_run(run_id, row["actor_id"])
    status = final["status"]
    charge = row["charge"]
    if charge is None:
        reconcile(key, status=status, run_id=run_id)
        # Apify's first terminal response can have preliminary costs.
        sleep(10)
        final = get_run(run_id, row["actor_id"])
        if final.get("status") != status:
            raise ValueError("Apify Actor status changed before billing settled")
        try:
            charge = provider_amount(final.get("usageTotalUsd"), ROUND_CEILING)
        except ValueError:
            print("Apify did not report a valid final charge. Reservation retained.")
    reconcile(key, status=status, run_id=run_id, charge=charge)
    if max_items is not None:
        records = dataset_items(final.get("defaultDatasetId"), omit=omit, max_items=max_items) if status == "SUCCEEDED" else []
    else:
        records = dataset_items(final.get("defaultDatasetId"), omit=omit)
    return row, run_id, status, charge, records


def current_funds():
    """Refresh and persist the account snapshot without reserving or dispatching a run."""
    with exclusive_lock(LEDGER):
        ledger = load()
        snapshot = sync_accounting(ledger)
        ledger["cycles"][snapshot["start"]] = snapshot
        write_json_atomic(LEDGER, ledger)
        return balance(ledger, snapshot)


def display_remaining():
    with exclusive_lock(LEDGER):
        ledger = load()
        try:
            snapshot = sync_accounting(ledger)
        except ValueError as exc:
            print(f"Remaining budget unverified: {exc}. Chargeable runs blocked.")
            cached = latest_snapshot(ledger)
            if cached:
                print(f"STALE cached balance USD {balance(ledger, cached)['available']}; permitted run USD 0")
        else:
            ledger["cycles"][snapshot["start"]] = snapshot
            write_json_atomic(LEDGER, ledger)
            funds = balance(ledger, snapshot)
            print(f"Remaining budget USD {funds['available']}")
            print_warning(funds, snapshot)
