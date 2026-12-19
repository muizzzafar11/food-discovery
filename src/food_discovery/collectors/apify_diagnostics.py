"""Read-only pricing and billing explanations for the existing Apify client."""

import json
import re
from urllib.parse import urlsplit

from food_discovery.collectors import apify


def actor_inputs(actor, *, creator=None, hashtag=None, query=None):
    from food_discovery.collectors.social_media import instagram, tiktok
    from food_discovery.discovery.creator_inventory import EMPTY
    from food_discovery.pipelines.creator_collection import creator_plan, instagram_creator_input

    if creator is not None or actor in apify.INSTAGRAM_CREATOR_ACTORS:
        if actor == apify.INSTAGRAM_HASHTAG_ACTOR or hashtag is not None or query is not None:
            raise ValueError("Use a creator with an Instagram creator Actor or TikTok Scraper")
        source = "instagram" if actor in apify.INSTAGRAM_CREATOR_ACTORS else "tiktok"
        if creator is None:
            if source == "instagram":
                return "representative creator", instagram_creator_input(actor, "example", 10)
            return "representative creator", creator_plan(source, "1", 10, manual=EMPTY)["input"]
        return "creator", creator_plan(source, creator, 10, actor_override=actor)["input"]
    adapter = tiktok if actor == apify.TIKTOK_ACTOR else instagram
    if hashtag is None and query is None:
        return "representative hashtag", adapter.actor_input(hashtag="food")
    return "keyword" if query is not None else "hashtag", adapter.actor_input(hashtag=hashtag, query=query)


def debug_actor(actor, *, creator=None, hashtag=None, query=None):
    data, pricing = apify.active_actor_pricing(actor)
    context, inputs = actor_inputs(actor, creator=creator, hashtag=hashtag, query=query)
    cap = apify.settings()[1]
    actor_id = apify.resource_id(data.get("id"), "Actor ID")
    model = label(pricing.get("pricingModel"))
    started = apify.utc_datetime(pricing["startedAt"], "pricing version")
    advertised = money_value(pricing.get("minimalMaxTotalChargeUsd"))
    print(f"{actor} | Actor ID {actor_id} | pricing {model} effective {started.isoformat()}")
    print(f"Input mode {context} | provider minimum USD {advertised} | configured run cap USD {cap}")
    if context.endswith("creator"):
        print("Actor input " + json.dumps(inputs))
    print("Provider-side protection " + ("maxTotalChargeUsd (pay-per-event)" if model == "PAY_PER_EVENT"
                                         else "unsupported by this collection mode"))
    per_event = pricing.get("pricingPerEvent")
    events = per_event.get("actorChargeEvents") if isinstance(per_event, dict) else None
    if isinstance(events, dict):
        for name, role in sorted(apify.event_roles(actor, events, inputs).items()):
            event = events[name]
            free = worst = "unavailable"
            if isinstance(event, dict):
                tiers = event.get("eventTieredPricingUsd")
                tier = tiers.get("FREE") if isinstance(tiers, dict) else None
                free = money_value(tier.get("tieredEventPriceUsd") if isinstance(tier, dict)
                                   else event.get("eventPriceUsd"))
                try:
                    worst = str(apify.event_price(event))
                except (AttributeError, KeyError, TypeError, ValueError):
                    pass
            print(f"  {label(name)} | {role} | free USD {free} | highest verified rate USD {worst}")
    try:
        minimum = apify.pricing_minimum(actor, data, pricing, inputs)
    except (AttributeError, KeyError, TypeError):
        print("Compatibility blocked | missing or malformed Actor event pricing metadata")
        return 1
    except ValueError as exc:
        print(f"Compatibility blocked | {exc}")
        return 1
    if cap == 0 or cap < minimum:
        print(f"Compatibility blocked | configured cap USD {cap} is below the effective minimum USD {minimum}"
              if minimum else "Compatibility blocked | configured cap is zero")
        return 1
    print(f"Compatibility verified for this input | effective minimum USD {minimum} | "
          "account affordability is checked separately at dispatch")
    return 0


def label(value):
    return value if apify.event_id(value) else "unavailable"


def money_value(value):
    try:
        return str(apify.provider_decimal(value))
    except ValueError:
        return "unavailable"


def debug_run(run_id, *, inspect_results=False):
    apify.resource_id(run_id, "Actor run ID")
    ledger = apify.load()
    matches = [(key, row) for key, row in ledger["runs"].items() if row["run_id"] == run_id]
    if len(matches) != 1 or not matches[0][1].get("actor_id"):
        raise ValueError("Run has no unique local Actor reservation to compare")
    reservation, row = matches[0]
    actor_id = apify.resource_id(row["actor_id"], "Actor ID")
    run = apify.get_run(run_id, actor_id)
    if inspect_results:
        return inspect_creator_results(reservation, row, run)
    cycle = ledger["cycles"][row["cycle"]]
    print(f"{row['actor']} | Actor ID {actor_id} | run {run_id} | status {label(run.get('status'))}")
    print(f"Reservation cycle {cycle['start']} to {cycle['end']} | cached usage USD {cycle['usage']}")
    print(f"Local confirmed USD {money_value(row['charge'])} | "
          f"provider usageTotalUsd {money_value(run.get('usageTotalUsd'))} | local posted {row['posted']}")
    for key in ("startedAt", "finishedAt"):
        if run.get(key) is not None:
            try:
                print(f"Run {key} {apify.utc_datetime(run[key], key).isoformat()}")
            except ValueError:
                print(f"Run {key} invalid")
    pricing = run.get("pricingInfo")
    if isinstance(pricing, dict):
        try:
            version = apify.utc_datetime(pricing.get("startedAt"), "run pricing version").isoformat()
        except ValueError:
            version = "unavailable"
        print(f"Run pricing {label(pricing.get('pricingModel'))} effective {version}")
    charged = apify.event_counts(run.get("chargedEventCounts"))
    accounted = apify.event_counts(run.get("accountedChargedEventCounts"))
    costs = run.get("eventUsage")
    costs = costs if isinstance(costs, dict) else {}
    for name in sorted(set(charged or {}) | set(accounted or {}) | costs.keys()):
        event = costs.get(name)
        cost = money_value(event.get("eventTotalUsd") if isinstance(event, dict) else None)
        used = charged.get(name, 0) if charged is not None else None
        billed = accounted.get(name, 0) if accounted is not None else None
        difference = used - billed if used is not None and billed is not None else "unknown"
        print(f"  {label(name)} | charged {used} | accounted {billed} | outstanding {difference} | event USD {cost}")
    try:
        reported = apify.provider_amount(run["usageTotalUsd"], apify.ROUND_CEILING)
        difference = apify.amount(row["charge"]) - reported
        print(f"Local minus provider charge at ledger precision USD {difference}")
    except (KeyError, ValueError):
        pass

    issue = apify.accounting_issue(row, cycle, run)
    if issue:
        print(f"Reconciliation ineligible | {issue}")
    elif row["posted"]:
        print("Fully accounted | already posted in the local ledger")
    elif not apify.amount(row["charge"]):
        print("Fully accounted | the local confirmed charge is zero")
    else:
        try:
            snapshot = apify.sync_accounting(ledger, observed_runs={run_id: run})
        except ValueError as exc:
            print(f"Run evidence is complete | account synchronization unavailable | {exc}")
            return 1
        print(f"Verified account cycle {snapshot['start']} to {snapshot['end']} | usage USD {snapshot['usage']}")
        if row["posted"]:
            print("Fully accounted | eligible for automatic reconciliation by usage --provider apify")
        else:
            print("Run evidence is complete | provider account usage has not reached the combined posting threshold")
    return 0



def inspect_creator_results(reservation, row, run):
    from food_discovery.pipelines.creator_collection import (
        APIFY_MODES, inspect_social_records, print_rejections, saved_creator_plan,
    )

    if run.get("status") != "SUCCEEDED":
        raise ValueError("Result inspection requires a successfully completed creator run")
    plan = saved_creator_plan(row["source"], row)
    dataset_id = apify.resource_id(run.get("defaultDatasetId"), "dataset ID")
    print(f"{row['actor']} | Actor ID {row['actor_id']} | run {row['run_id']} | "
          f"status SUCCEEDED | dataset {dataset_id}")
    print("Reading existing dataset metadata can incur standard Apify platform usage.")
    omit = (*APIFY_MODES[plan["source"]][2], "displayUrl", "ownerProfilePicUrl", "images")
    records = apify.dataset_items(dataset_id, max_items=plan["limit"], omit=omit)
    valid, rejected, pinned, withheld, _ = inspect_social_records(plan, records)
    fields = {label(key) for record in records if isinstance(record, dict) for key in record}
    errors = sum(reason == "provider_error_record" for reason, *_ in rejected)
    passing = len(valid) + pinned + withheld
    print(f"Dataset items {len(records)} | Reel/video records passing validation {passing} | "
          f"provider error records {errors} | other rejected {len(rejected) - errors}")
    print("Response fields " + (", ".join(sorted(fields)) if fields else "none"))
    print_rejections(rejected)
    if plan["source"] == "instagram":
        for record in records:
            if not isinstance(record, dict) or record.get("error") != "no_items":
                continue
            if any(numeric_profile_route(record.get(key), plan["author_id"]) for key in ("inputUrl", "url")):
                print("Provider no_items response refers to an Instagram profile path containing the numeric author ID.")
            messages = record.get("requestErrorMessages")
            if isinstance(messages, list) and messages:
                blocked = sum(isinstance(message, str) and re.search(r"\bBLOCKED\b", message, re.I) is not None
                              for message in messages)
                print(f"Provider request errors {len(messages)} | messages with a blocked marker {blocked}")
            break
    if valid and row["charge"] is not None:
        if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", reservation):
            print(f"Eligible for reprocessing with collect --source {plan['source']} --resume {reservation}.")
        else:
            print("Eligible for reprocessing from the original reservation.")
    elif valid:
        print("Reprocessing requires confirming the charge on the existing reservation.")
    else:
        print("No content can be recovered from this dataset using the current validation and filters.")
    return 0


def numeric_profile_route(value, author_id):
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and url.netloc.lower() in ("instagram.com", "www.instagram.com")
                and url.path.strip("/") == author_id)
    except ValueError:
        return False
