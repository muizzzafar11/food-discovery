"""Generate reviewable profile pairs and keep manual identities authoritative."""

import re
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

from food_discovery.core.api_usage import write_json_atomic
from food_discovery.discovery.creator_inventory import (
    caption, evidence_rows, handle, load_manual, profile_key, profile_metadata, read_optional, validate_manual,
)

PUBLIC_LINK = re.compile(
    r"\b(?:my|our|follow me on|follow us on) (?:instagram|tiktok|youtube)\s*:?\s*(https://[^\s<>,)]+)",
    re.I,
)


def observed_cross_links(data_dir, keys):
    links = {}
    for source in sorted({source for source, _ in keys}):
        for stage in ("processed", "raw"):
            for row in evidence_rows(data_dir, stage, source):
                key = source, profile_metadata(source, row)[1]
                if key in keys:
                    links.setdefault(key, set()).update(PUBLIC_LINK.findall(caption(row)))
    return links


def name_evidence(left, right):
    for a in left:
        a = " ".join(a.casefold().split())
        for b in right:
            b = " ".join(b.casefold().split())
            if min(len(a), len(b)) >= 5 and (a == b or SequenceMatcher(None, a, b).ratio() >= 0.92):
                return "Similar public display names"
    return None


def matching_evidence(left, right, links):
    evidence = []
    a, b = profile_key(left), profile_key(right)
    handles_a, handles_b = (set(row["observed_usernames"]) | ({row["username"]} if row["username"] else set())
                            for row in (left, right))
    if shared := sorted(handles_a & handles_b):
        evidence.append("Shared normalized username: " + ", ".join(shared))
    if name := name_evidence(left["display_names"], right["display_names"]):
        evidence.append(name)
    for origin, target, handles in ((a, b, handles_b), (b, a, handles_a)):
        for url in sorted(links.get(origin, ())):
            if handle(url, target[0]) in handles or (
                target[0] == "youtube" and url in (
                    f"https://www.youtube.com/channel/{target[1]}", f"https://youtube.com/channel/{target[1]}",
                )
            ):
                evidence.append(f"Explicit public self-link from {origin[0]} to {target[0]}")
                break
    return evidence


def resolve_creators(data_dir=Path("data"), *, manual=None):
    manual = load_manual() if manual is None else validate_manual(manual)
    root = data_dir / "creators"
    discovered = read_optional(root / "discovered.json", None)
    if discovered is None:
        raise ValueError("Run discover-creators before resolve-creators.")
    profiles = sorted(discovered["profiles"], key=profile_key)
    keys = {profile_key(row) for row in profiles}
    verified = {profile_key(profile): creator["id"] for creator in manual["creators"] for profile in creator["profiles"]}
    rejected = {tuple(sorted(map(profile_key, row["profiles"]))) for row in manual["rejected_matches"]}
    links = observed_cross_links(data_dir, keys)
    candidates, conflicts = [], []
    for left, right in combinations(profiles, 2):
        a, b = profile_key(left), profile_key(right)
        if a[0] == b[0] or (a, b) in rejected or (a in verified and verified[a] == verified.get(b)):
            continue
        if evidence := matching_evidence(left, right, links):
            candidate = dict(profiles=[dict(source=source, author_id=author_id) for source, author_id in (a, b)],
                             evidence=evidence)
            if a in verified and b in verified:
                conflicts.append(dict(candidate, creator_ids=[verified[a], verified[b]]))
            else:
                candidates.append(candidate)
    def review_priority(candidate):
        evidence = candidate["evidence"]
        if any(reason.startswith("Explicit public self-link") for reason in evidence):
            return 0
        if any(reason.startswith("Shared normalized username") for reason in evidence):
            return 1
        return 2

    candidates.sort(key=review_priority)
    confirmed = sorted(manual["creators"], key=lambda row: row["id"])
    resolved = dict(
        profile_count=len(keys), confirmed_creators=confirmed, verified_association_count=len(verified),
        independent_profiles=[dict(source=s, author_id=a) for s, a in sorted(keys - verified.keys())],
        unobserved_verified_profiles=[dict(source=s, author_id=a) for s, a in sorted(verified.keys() - keys)],
        unresolved_content=discovered["unresolved_content"], conflicts=conflicts,
    )
    output = dict(candidates=candidates, rejected_matches=manual["rejected_matches"])
    write_json_atomic(root / "resolved.json", resolved)
    write_json_atomic(root / "candidates.json", output)
    return resolved, output
