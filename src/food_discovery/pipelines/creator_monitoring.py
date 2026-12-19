"""Manually invoked, bounded creator monitoring with atomic checkpoints."""

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from food_discovery.collectors import apify
from food_discovery.core.api_usage import exclusive_lock, get_remaining_usage, write_json_atomic
from food_discovery.discovery.creator_inventory import load_manual, profile_key, read_optional
from food_discovery.pipelines.creator_collection import (
    CreatorRunError, cached_apify_funds, collect_creator, creator_plan, creator_target, preview_creator, print_result,
)

STATE = Path("data/creators/monitoring.json")


def monitor_creators(*, source=None, selector=None, max_creators=3, limit=5, dry_run=False, manual=None):
    if type(max_creators) is not int or not 1 <= max_creators <= 10:
        raise ValueError("--max-creators must be between 1 and 10")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("--limit-per-creator must be between 1 and 50")
    if selector is not None and source is None:
        raise ValueError("--creator requires --source for monitoring")
    manual = load_manual() if manual is None else manual
    eligible = [profile_key(profile) for creator in manual["creators"] for profile in creator["profiles"]
                if profile.get("monitoring_enabled", False) and not profile.get("excluded", False)
                and (source is None or profile["source"] == source)]
    if selector is not None:
        target = source, creator_target(source, selector, manual)
        if target not in eligible:
            raise ValueError("Selected creator profile is not enabled for monitoring")
        eligible = [target]
    if dry_run or not eligible:
        return monitor_plan(eligible, manual, max_creators, limit, dry_run=dry_run)
    with exclusive_lock(STATE):
        return monitor_plan(eligible, manual, max_creators, limit, dry_run=False)


def monitor_plan(eligible, manual, maximum, limit, *, dry_run):
    state = read_optional(STATE, {}) if eligible else {}
    if not isinstance(state, dict):
        raise ValueError("Invalid creator monitoring state")
    for profiles in state.values():
        if not isinstance(profiles, dict) or any(not isinstance(row, dict) for row in profiles.values()):
            raise ValueError("Invalid creator monitoring profile state")

    def last_attempt(key):
        source, author_id = key
        value = state.get(source, {}).get(author_id, {}).get("last_attempted_at")
        if value is not None and not isinstance(value, str):
            raise ValueError("Invalid creator monitoring attempt timestamp")
        return value or "", key

    selected = sorted(eligible, key=last_attempt)[:maximum]
    summary = Counter(eligible=len(eligible), skipped=len(eligible) - len(selected))
    plans = []
    for source, author_id in selected:
        try:
            plans.append(creator_plan(source, author_id, limit, manual=manual, monitoring=True))
        except ValueError as exc:
            print(f"Skipped {source} {author_id} | {exc}")
            summary["skipped"] += 1
    paid = [plan for plan in plans if plan["provider"] == "apify"]
    youtube_count = len(plans) - len(paid)
    apify_maximum = apify.settings()[1] * len(paid) if paid else Decimal(0)
    funds = cached_apify_funds() if paid else None
    print(f"Eligible {len(eligible)} | planned provider runs {len(plans)} | "
          f"planned content {limit * len(plans)} | maximum Apify Actor charges USD {apify_maximum}")
    if paid:
        print_funds(funds, label="Cached")
    if dry_run:
        for plan in plans:
            preview_creator(plan)
        if paid and funds is not None and apify_maximum > funds["available"]:
            print("The full Apify plan exceeds cached available funds. Live preflight would require sufficient verified funds.")
        print(f"Dry run | attempted 0 | skipped {summary['skipped']}")
        return 0
    if not plans:
        return print_summary(summary, Decimal(0), funds, bool(paid))

    try:
        if youtube_count and get_remaining_usage("youtube", "read") < 3 * youtube_count:
            raise apify.BudgetUnavailable("Insufficient local YouTube quota for the full monitoring plan")
        if paid:
            cap = apify.settings()[1]
            by_actor = {plan["actor"]: plan["input"] for plan in paid}
            for actor, inputs in sorted(by_actor.items()):
                _, minimum = apify.verify_actor_pricing(actor, inputs)
                if cap <= 0 or cap < minimum:
                    raise apify.BudgetUnavailable(f"Configured Apify cap USD {cap} is below {actor} minimum USD {minimum}")
            funds = apify.current_funds()
            if apify_maximum > funds["available"]:
                raise apify.BudgetUnavailable(f"Monitoring requires up to USD {apify_maximum}; "
                                              f"verified available USD {funds['available']}")
    except (ValueError, OSError) as exc:
        print(f"Monitoring plan skipped | {exc}")
        summary["skipped"] += len(plans)
        print_summary(summary, Decimal(0), funds, bool(paid))
        return 1

    confirmed = Decimal(0)
    for plan in plans:
        source, author_id = plan["source"], plan["author_id"]
        profiles = state.setdefault(source, {})
        checkpoint = dict(profiles.get(author_id, {}))
        checkpoint.update(last_attempted_at=datetime.now(UTC).isoformat(), outcome="attempting",
                          new_count=0, duplicate_count=0, invalid_count=0, returned_count=0)
        checkpoint.pop("failure", None)
        profiles[author_id] = checkpoint
        # Persist the attempt before dispatch. Any interruption preserves the previous success time.
        write_json_atomic(STATE, state)
        summary["attempted"] += 1
        summary["requested"] += plan["limit"]
        try:
            results = collect_creator(plan)
        except apify.BudgetUnavailable as exc:
            checkpoint.update(outcome="skipped", failure=str(exc))
        except (ValueError, OSError) as exc:
            if isinstance(exc, CreatorRunError) and exc.charge is not None:
                confirmed += apify.amount(exc.charge)
            checkpoint.update(outcome="failed", failure=str(exc))
        else:
            print_result(plan, results)
            duplicates = results["existing"] + results["duplicates"]
            checkpoint.update(new_count=results["new"], duplicate_count=duplicates, invalid_count=results["invalid"],
                              returned_count=results["returned"], potentially_incomplete=results["potentially_incomplete"])
            summary.update(dict(returned=results["returned"], new=results["new"], duplicates=duplicates,
                                invalid=results["invalid"]))
            if results["charge"] is not None:
                confirmed += apify.amount(results["charge"])
            if results.get("error") or results["invalid"]:
                checkpoint.update(outcome="failed", failure=results.get("error") or "Provider returned invalid content")
            elif results["potentially_incomplete"]:
                checkpoint.update(outcome="failed", failure="Incomplete result window; previous checkpoint retained")
            else:
                checkpoint.update(outcome="successful", last_successful_at=datetime.now(UTC).isoformat())
                dates = [date for date in (checkpoint.get("latest_published_at"), results["latest"]) if date]
                if dates:
                    checkpoint["latest_published_at"] = max(dates)
        summary[checkpoint["outcome"]] += 1
        if checkpoint.get("failure"):
            print(f"{source} {author_id} | {checkpoint['outcome']} | {checkpoint['failure']}")
        write_json_atomic(STATE, state)

    if paid:
        # Reconciled immediately after each run. Refresh account totals to show posting and holds.
        try:
            funds = apify.current_funds()
        except (ValueError, OSError) as exc:
            print(f"Latest Apify balance unverified | {exc}")
            funds = cached_apify_funds()
            print_funds(funds, label="Cached after runs")
            funds = None
    return print_summary(summary, confirmed, funds, bool(paid))


def print_funds(funds, *, label):
    if funds is None:
        print(f"{label} Apify balance unavailable")
        return
    print(f"{label} Apify remaining USD {funds['available']} | pending reservations USD {funds['pending']} | "
          f"confirmed awaiting account posting USD {funds['unposted']}")


def print_summary(summary, confirmed, funds, paid):
    print(f"Eligible {summary['eligible']} | attempted {summary['attempted']} | successful {summary['successful']} | "
          f"skipped {summary['skipped']} | failed {summary['failed']}")
    print(f"Requested {summary['requested']} | returned {summary['returned']} | new {summary['new']} | "
          f"duplicates {summary['duplicates']} | invalid {summary['invalid']}")
    if paid:
        print(f"Confirmed Apify charges from checked runs USD {confirmed}")
        print_funds(funds, label="Reported")
    return int(bool(summary["failed"]))
