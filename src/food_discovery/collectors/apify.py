"""Apify REST client and shared, locked monetary reservation ledger."""
import json
import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from time import sleep
from uuid import uuid4

import httpx

from food_discovery.collectors.social_config import enabled, source_provider
from food_discovery.core.api_usage import exclusive_lock, write_json_atomic, unique_keys

LEDGER = Path("data/usage/apify.json")
API = "https://api.apify.com/v2"
TERMINAL = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
TRANSITIONAL = {"READY", "RUNNING", "TIMING-OUT", "ABORTING"}
TIKTOK_ACTOR = "clockworks/tiktok-scraper"
TIKTOK_ADD_ONS = {
    "filter-applied", "popularity-filter-applied", "follower-dataset-item",
    "mobile-filter-sorting-applied", "video-download", "comment-dataset-item",
    "scrape-as-in-country", "transcription-minute", "ai-video-description", "ai-video-summary",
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


def provider_amount(value, rounding):
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        raise ValueError("expected a nonnegative decimal")
    try:
        number = Decimal(value)
        if not number.is_finite() or number < 0 or number.adjusted() > 12:
            raise ValueError("expected a finite, nonnegative decimal in range")
        if number.as_tuple().exponent < -12:
            return number.quantize(MONEY_PRECISION, rounding=rounding)
        return number
    except InvalidOperation:
        raise ValueError("expected a finite, nonnegative decimal in range") from None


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


def accounted_run(row, cycle, data):
    """Attribute only a complete, terminal run's event bill to its original cycle."""
    try:
        if data.get("status") != row["status"] or data["pricingInfo"]["pricingModel"] != "PAY_PER_EVENT":
            return False
        finished = utc_datetime(data["finishedAt"], "Actor run finishedAt")
        if (finished < utc_datetime(row["timestamp"], "reservation timestamp")
                or cycle_expired(finished, utc_datetime(cycle["end"], "cycle end"))):
            return False
        charged = data["chargedEventCounts"]
        accounted = data["accountedChargedEventCounts"]
        events = data["eventUsage"]
        if not isinstance(charged, dict) or not charged or charged != accounted or not isinstance(accounted, dict):
            return False
        if any(type(count) is not int or count <= 0 for count in (*charged.values(), *accounted.values())):
            return False
        if not isinstance(events, dict) or events.keys() != charged.keys():
            return False
        total = sum(provider_amount(event["eventTotalUsd"], ROUND_CEILING) for event in events.values())
        return total == amount(row["charge"]) == provider_amount(data["usageTotalUsd"], ROUND_CEILING)
    except (KeyError, TypeError, AttributeError, ValueError):
        return False


def sync_accounting(ledger):
    """Keep uncertain holds and read account usage again after any run-level billing proof."""
    snapshot = verify_snapshot(ledger)
    accounted = []
    for row in ledger["runs"].values():
        if row["posted"] or row["charge"] is None or not row.get("actor_id"):
            continue
        if not amount(row["charge"]):
            continue
        try:
            run = get_run(row["run_id"], row["actor_id"])
        except ValueError:
            continue
        if accounted_run(row, ledger["cycles"][row["cycle"]], run):
            accounted.append(row)
    if accounted:
        refreshed = verify_snapshot(ledger)
        if refreshed["start"] < snapshot["start"]:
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


def reserve_run(source, actor, pricing_model, minimum_charge, *, actor_id=None, actor_input=None):
    """Reserve once before dispatch. Caller supplies verified pricing and mandatory startup charge."""
    if source_provider(source) != "apify" or not actor or pricing_model != "PAY_PER_EVENT":
        raise ValueError("Only reviewed pay-per-event Apify Actors can be bounded")
    minimum = amount(minimum_charge)
    with exclusive_lock(LEDGER):
        ledger = load()
        if actor_input is not None:
            for key, row in ledger["runs"].items():
                if (row["source"] == source and row["actor"] == actor and not row.get("collected")
                        and row.get("input") == actor_input):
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


def verify_actor_pricing(actor):
    """Check current, effective pricing before creating a hold or dispatching."""
    if not re.fullmatch(r"[\w-]+/[\w-]+", actor, re.ASCII):
        raise ValueError("Invalid Apify Actor slug")
    data = object_data(request("GET", f"/actors/{actor.replace('/', '~')}", "Actor metadata"),
                       "Actor metadata")
    now = datetime.now(UTC)
    try:
        actor_id = resource_id(data["id"], "Actor ID")
        history = [(utc_datetime(row["startedAt"], "pricingInfos.startedAt"), row)
                   for row in data["pricingInfos"]]
        active_since = max(start for start, _ in history if start <= now)
        pricing, = (row for start, row in history if start == active_since)
        if pricing["pricingModel"] != "PAY_PER_EVENT":
            raise ValueError("current pricing model must be PAY_PER_EVENT")
        platform_paid_by_user = pricing.get("isPPEPlatformUsagePaidByUser")
        if platform_paid_by_user is not False and platform_paid_by_user is not None:
            raise ValueError("platform costs must be included")
        events = pricing["pricingPerEvent"]["actorChargeEvents"]
        primary, = (name for name, event in events.items() if event.get("isPrimaryEvent") is True)
        allowed = {primary, "apify-actor-start"}
        if actor == TIKTOK_ACTOR:
            allowed |= TIKTOK_ADD_ONS | {"actor-start"}
        if primary in {"apify-actor-start", "actor-start"} or events.keys() - allowed:
            raise ValueError("unexpected charge events")
        event_price(events[primary])
        startup = Decimal(0)
        if "apify-actor-start" in events:
            memory = data["defaultRunOptions"]["memoryMbytes"]
            if type(memory) is not int or memory < 128:
                raise ValueError("invalid Actor startup memory")
            startup = event_price(events["apify-actor-start"]) * ((memory + 1023) // 1024)
        if actor == TIKTOK_ACTOR and "actor-start" in events:
            startup += event_price(events["actor-start"])
        minimum = pricing.get("minimalMaxTotalChargeUsd")
        return actor_id, max(startup, provider_amount(0 if minimum is None else minimum, ROUND_CEILING))
    except (AttributeError, KeyError, TypeError):
        raise ValueError("Cannot verify Apify Actor pricing metadata. Chargeable run blocked") from None
    except ValueError as exc:
        # Python unpacking errors and the validations above contain no provider values.
        raise ValueError(f"Cannot verify Apify Actor pricing ({exc}). Chargeable run blocked") from None


def start_run(source, actor, actor_input):
    if source_provider(source) != "apify":
        raise ValueError("Apify must be selected for collection")
    actor_id, minimum = verify_actor_pricing(actor)
    key, params = reserve_run(source, actor, "PAY_PER_EVENT", minimum,
                              actor_id=actor_id, actor_input=actor_input)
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


def dataset_items(dataset_id, *, omit=None):
    dataset_id = resource_id(dataset_id, "dataset ID")
    rows = []
    expected_total = None
    for _ in range(1000):
        params = {"format": "json", "offset": len(rows), "limit": 100}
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
        if expected_total is not None and total != expected_total:
            raise ValueError("Apify dataset size changed during retrieval")
        expected_total = total
        rows.extend(page)
        if len(rows) == total:
            return rows
        if not page:
            break
    raise ValueError("Apify dataset retrieval did not reach the end of results")


def finish_run(key, source, actor, *, run_id=None, omit=None):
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
    records = dataset_items(final.get("defaultDatasetId"), omit=omit)
    return row, run_id, status, charge, records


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
