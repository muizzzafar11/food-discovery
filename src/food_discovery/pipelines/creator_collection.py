"""Targeted collection through the existing public metadata providers."""

import json
import re
from collections import Counter
from pathlib import Path

from food_discovery.collectors import apify
from food_discovery.collectors.social_config import instagram_creator_actor, source_provider
from food_discovery.collectors.social_media import instagram, tiktok, youtube
from food_discovery.core.api_usage import get_remaining_usage
from food_discovery.discovery.creator_inventory import handle, load_manual, profile_key, publication, read_optional
from food_discovery.storage.social_raw import merge_records, string_id

DISCOVERED = Path("data/creators/discovered.json")
INSTAGRAM_OMIT = (*instagram.COMMENT_FIELDS, "transcript", "downloadedVideo", "downloadedVideoUrl",
                  "videoUrl", "audioUrl", "childPosts", "taggedUsers", "sponsors")
APIFY_MODES = {
    "instagram": (apify.INSTAGRAM_CREATOR_ACTORS, instagram, INSTAGRAM_OMIT),
    "tiktok": ((tiktok.ACTOR,), tiktok, tiktok.OMIT),
}


class CreatorRunError(ValueError):
    def __init__(self, message, *, charge):
        super().__init__(message)
        self.charge = charge


def creator_target(source, selector, manual):
    """Resolve a supplied handle only if local evidence identifies one stable ID."""
    configured = {profile_key(profile): profile for creator in manual["creators"] for profile in creator["profiles"]}
    if (source == "youtube" and youtube.CHANNEL_ID.fullmatch(selector)) or (
        source in APIFY_MODES and string_id(selector)
    ):
        target = selector
    else:
        username = handle(selector, source)
        if source == "youtube" or not username:
            raise ValueError("Use a YouTube channel ID or a known Instagram or TikTok handle or author ID")
        artifact = read_optional(DISCOVERED, {})
        matches = {
            row["author_id"] for row in artifact.get("profiles", []) if row["source"] == source
            and username in row["observed_usernames"]
        }
        matches.update(author_id for (platform, author_id), profile in configured.items()
                       if platform == source and username == handle(profile.get("username"), source))
        if len(matches) != 1:
            raise ValueError("Creator handle is unknown or ambiguous. Use a stable author ID.")
        target = matches.pop()
        if not string_id(target):
            raise ValueError("Creator handle has no supported stable author ID")
    if configured.get((source, target), {}).get("excluded", False):
        raise ValueError("Creator profile is explicitly excluded")
    return target


def instagram_selector(selector, target, manual):
    if not string_id(selector):
        return handle(selector, "instagram")
    configured = next((profile.get("username") for creator in manual["creators"]
                       for profile in creator["profiles"] if profile_key(profile) == ("instagram", target)), None)
    if configured:
        return handle(configured, "instagram")
    discovered = read_optional(DISCOVERED, {})
    handles = {username for profile in discovered.get("profiles", [])
               if profile_key(profile) == ("instagram", target) for username in profile["observed_usernames"]}
    if len(handles) > 1:
        raise ValueError("Instagram author ID has multiple known handles. Select the current username explicitly.")
    return next(iter(handles), target)


def creator_plan(source, selector, limit, *, manual=None, monitoring=False, actor_override=None):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Creator result limit must be between 1 and 50")
    provider = source_provider(source)
    if provider not in {"youtube", "apify"}:
        raise ValueError(f"Creator profile collection is unsupported by {provider}")
    manual = load_manual() if manual is None else manual
    target = creator_target(source, selector, manual)
    actor, inputs = None, None
    if source == "instagram":
        actor = actor_override or instagram_creator_actor()
        username = instagram_selector(selector, target, manual)
        if not username or not re.fullmatch(r"[a-z0-9_.]{1,30}", username):
            raise ValueError("Instagram needs a valid public username or numeric ID")
        inputs = instagram_creator_input(actor, username, limit, monitoring=monitoring)
    elif source == "tiktok":
        actor = tiktok.ACTOR
        inputs = dict(tiktok.METADATA_OPTIONS, profiles=[target], resultsPerPage=limit,
                      profileScrapeSections=["videos"], profileSorting="latest", excludePinnedPosts=monitoring,
                      scrapeRelatedVideos=False)
    return dict(source=source, selector=selector, author_id=target, provider=provider,
                limit=limit, actor=actor, input=inputs, monitoring=monitoring)


def instagram_creator_input(actor, username, limit, *, monitoring=False):
    if actor == apify.INSTAGRAM_GENERAL_ACTOR:
        if string_id(username):
            raise ValueError("The Instagram Scraper needs a known public username for profile Reel collection")
        return dict(directUrls=[f"https://www.instagram.com/{username}/"], resultsType="reels", resultsLimit=limit)
    if actor != apify.INSTAGRAM_REEL_ACTOR:
        raise ValueError("Unreviewed Instagram creator Actor")
    return dict(username=[username], resultsLimit=limit, skipPinnedPosts=monitoring,
                includeSharesCount=False, includeTranscript=False, includeDownloadedVideo=False)


def cached_apify_funds():
    ledger = apify.load()
    snapshot = apify.latest_snapshot(ledger)
    return apify.balance(ledger, snapshot) if snapshot else None


def preview_creator(plan):
    source, provider = plan["source"], plan["provider"]
    print(f"Source {source} | provider {provider} | creator author ID {plan['author_id']} | requested {plan['limit']}")
    if provider == "youtube":
        print("YouTube plan: channels.list → playlistItems.list → videos.list | at most 3 read units")
        print(f"Local YouTube read quota remaining: {get_remaining_usage('youtube', 'read')} units")
        print("Channel access, uploads and provider quota require live verification.")
    else:
        _, cap, _ = apify.settings()
        print(f"Actor {plan['actor']} | input {json.dumps(plan['input'], ensure_ascii=False)}")
        if plan["actor"] == apify.INSTAGRAM_REEL_ACTOR and string_id(plan["input"]["username"][0]):
            print("No known username for this ID. Numeric profile lookup can return no items.")
        print(f"Configured maximum USD {cap} | shared monthly Apify budget")
        funds = cached_apify_funds()
        if funds is not None:
            print(f"Cached available USD {funds['available']} (offline snapshot)")
        if plan["actor"] == apify.INSTAGRAM_GENERAL_ACTOR:
            print("Reviewed pay-per-event result rate and minimum cap USD 0.0027. "
                  "Current pricing is verified before dispatch.")
            if plan["monitoring"]:
                print("This Actor's Reels mode filters identified pinned Reels locally; they may consume result slots.")
        if source == "tiktok":
            print("Previously reviewed TikTok Actor minimum USD 0.50. The default USD 0.25 cap is below it.")
        print("Current Actor billing model, minimum cap, account balance and profile access require live verification.")


def validate_social_item(source, record, expected_author):
    if source == "instagram":
        content, reason = instagram.creator_reel(record)
    elif not isinstance(record, dict):
        content, reason = None, "malformed_record"
    elif record.get("error"):
        content, reason = None, "provider_error_record"
    elif isinstance(record.get("authorMeta"), dict) and record["authorMeta"].get("privateAccount") is True:
        content, reason = None, "unavailable_content"
    elif not string_id(record.get("id")):
        content, reason = None, "missing_content_id"
    else:
        content = tiktok.standardize_video(record)
        reason = None if content else "missing_content_url"
    if content is None:
        return None, reason
    if content["author_id"] is None:
        return None, "missing_creator_identity"
    if content["author_id"] != expected_author:
        return None, "creator_identity_mismatch"
    return content, None


def inspect_social_records(plan, records):
    valid, dates, rejected = [], [], []
    pinned = 0
    for index, record in enumerate(records, start=1):
        content, reason = validate_social_item(plan["source"], record, plan["author_id"])
        if reason:
            evidence = record if isinstance(record, dict) else {}
            reference = string_id(evidence.get("id")) or string_id(evidence.get("pk"))
            code = evidence.get("error")
            display_code = code if code in ("no_items", "not_found", "private", "unavailable") else None
            rejected.append((reason, index, reference, display_code))
            continue
        if plan.get("monitoring") and record.get("isPinned") is True:
            pinned += 1
            continue
        valid.append(record)
        if instant := publication(content["published_at"]):
            dates.append(instant)
    # A mixed-account response cannot establish that the Actor queried the intended profile.
    withheld = len(valid) if any(reason == "creator_identity_mismatch" for reason, *_ in rejected) else 0
    if withheld:
        valid, dates = [], []
    return valid, rejected, pinned, withheld, max(dates, default=None)


def print_rejections(rejected):
    for reason, count in sorted(Counter(row[0] for row in rejected).items()):
        examples = []
        for _, index, reference, code in [row for row in rejected if row[0] == reason][:3]:
            example = f"item {index}" + (f" ID {reference}" if reference else "") + (f" ({code})" if code else "")
            examples.append(example)
        print(f"Rejected {count} | {reason} | {', '.join(examples)}")


def social_result(plan, records, run_id):
    source, target = plan["source"], plan["author_id"]
    _, adapter, omit = APIFY_MODES[source]
    actor = plan["actor"]
    valid, rejected, pinned, withheld, latest = inspect_social_records(plan, records)
    provenance = dict(actor=actor, run_id=run_id, method="creator", author_id=target)

    def standardize(record):
        return validate_social_item(source, record, target)[0]

    counts = (merge_records(adapter.RAW_PATH, source, valid, standardize, adapter.aliases, provenance, omit=omit)
              if valid else dict(new=0, existing=0, duplicates=0))
    return dict(counts, collected_ids=[standardize(r)["source_id"] for r in valid] if source == "tiktok" else [], returned=len(records), invalid=len(rejected), filtered=pinned + withheld, latest=latest,
                rejected=rejected, pinned=pinned, withheld=withheld,
                potentially_incomplete=(len(records) >= plan["limit"] or bool(rejected or pinned)
                                        or (plan.get("monitoring") and actor == apify.INSTAGRAM_GENERAL_ACTOR)))


def collect_creator(plan, *, reservation=None, run_id=None):
    target, source, limit = plan["author_id"], plan["source"], plan["limit"]
    if source == "youtube":
        if get_remaining_usage("youtube", "read") < 3:
            raise ValueError("Insufficient local YouTube quota for a creator check")
        rows, returned, filtered, invalid, incomplete = youtube.channel_uploads(target, limit)
        dates = [date for row in rows if (date := publication(row["snippet"].get("publishedAt")))]
        counts = youtube.merge_videos(rows, dict(provider="youtube", method="creator", author_id=target))
        return dict(counts, returned=returned, filtered=filtered, invalid=invalid,
                    latest=max(dates, default=None), potentially_incomplete=incomplete or bool(invalid), charge=None)
    actor = plan["actor"]
    if reservation is None:
        reservation = apify.start_run(source, actor, plan["input"], creator_id=target,
                                      monitoring=actor == apify.INSTAGRAM_GENERAL_ACTOR and plan["monitoring"])
    try:
        reservation_row, run_id, status, charge, records = apify.finish_run(
            reservation, source, actor, run_id=run_id, omit=APIFY_MODES[source][2], max_items=limit,
        )
        if charge is None:
            raise ValueError("Apify charge is unresolved")
        charge = apify.amount(charge)
        if status != "SUCCEEDED":
            apify.reconcile(reservation, status=status, run_id=run_id, charge=charge, collected=True)
            return dict(new=0, existing=0, duplicates=0, invalid=0, filtered=0, returned=0,
                        latest=None, potentially_incomplete=True, charge=charge, error=f"Apify creator run {status}")
        results = social_result(plan, records, run_id)
        apify.reconcile(reservation, status=status, run_id=run_id, charge=charge,
                        results=len(records), collected=True)
    except (ValueError, OSError) as exc:
        row = apify.load()["runs"].get(reservation, {})
        advice = "" if row.get("collected") else f". Recover with --source {source} --resume {reservation}"
        raise CreatorRunError(f"{exc}{advice}", charge=row.get("charge")) from None
    if charge >= apify.amount(reservation_row.get("reserved", "0")):
        results["potentially_incomplete"] = True
    from food_discovery.pipelines.transcription_pipeline import auto_native
    auto_native(source, results.pop("collected_ids", []))
    return dict(results, charge=charge)


def saved_creator_plan(source, row):
    """Use the original target and input when reading an existing run."""
    if source not in APIFY_MODES or row.get("source") != source or row.get("actor") not in APIFY_MODES[source][0]:
        raise ValueError("Unknown creator collection reservation for this source")
    inputs = row.get("input")
    author_id = apify.creator_reservation_id(row)
    limit_key, pinned_key = (("resultsLimit", "skipPinnedPosts") if source == "instagram"
                             else ("resultsPerPage", "excludePinnedPosts"))
    limit = inputs.get(limit_key) if isinstance(inputs, dict) else None
    if author_id is None or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Invalid creator reservation input or identity")
    return dict(source=source, author_id=author_id, actor=row["actor"], input=inputs,
                limit=limit, monitoring=row.get("monitoring") is True or inputs.get(pinned_key) is True)


def resume_creator(source, reservation, run_id=None):
    row = apify.load()["runs"].get(reservation, {})
    plan = saved_creator_plan(source, row)
    creator_target(source, plan["author_id"], load_manual())
    results = collect_creator(plan, reservation=reservation, run_id=run_id)
    return print_result(plan, results)


def print_result(plan, results):
    print(f"{plan['source']} creator {plan['author_id']} | requested {plan['limit']} | "
          f"returned {results['returned']} | new {results['new']} | "
          f"duplicates {results['existing'] + results['duplicates']} | invalid {results['invalid']} | "
          f"filtered {results['filtered']}")
    if results["charge"] is not None:
        print(f"Confirmed Apify charge USD {results['charge']}")
    if results["potentially_incomplete"]:
        print("Coverage may be incomplete. This check used a bounded result window.")
    print_rejections(results.get("rejected", []))
    if results.get("pinned"):
        print(f"Filtered {results['pinned']} pinned posts returned during monitoring.")
    if results.get("withheld"):
        print(f"Withheld {results['withheld']} otherwise valid items because the response mixed creator identities.")
    if results["returned"] and results["invalid"] == results["returned"]:
        print("All returned items were rejected. Review the rejection reasons or inspect the existing run before collecting again.")
    if results.get("error"):
        print(results["error"])
    return int(bool(results["invalid"] or results.get("error")))
