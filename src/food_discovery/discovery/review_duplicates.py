"""Read-only review-pair inspection. Confirmation requires an explicit manual group."""
from itertools import combinations
from hashlib import sha256
import json
from pathlib import Path
from difflib import SequenceMatcher

from food_discovery.discovery.creator_inventory import SOURCES, caption, load_manual, read_optional
from food_discovery.core.config import inventory_directory
from food_discovery.matching.normalization import normalize_text
from food_discovery.extraction.comparison import observations


def manual_groups():
    groups = read_optional(inventory_directory() / "review_groups.json", [])
    seen, names = set(), set()
    for row in groups:
        refs = [(r["source"], r["source_id"]) for r in row["members"]]
        if (not row.get("id") or row["id"] in names or not isinstance(row.get("evidence"),str) or not row["evidence"].strip() or
            len(set(s for s, _ in refs)) < 2 or any(s not in SOURCES or not isinstance(i,str) or not i for s,i in refs)
            or len(set(refs)) != len(refs) or seen.intersection(refs)):
            raise ValueError("Invalid or contradictory manual review group")
        seen.update(refs)
        names.add(row["id"])
    return groups


def inspect_reviews(data=Path("data"), source=None):
    verified = {(p["source"],p["author_id"]): c["id"] for c in load_manual()["creators"] for p in c["profiles"]}
    groups = manual_groups()
    confirmed = {(r["source"],r["source_id"]): g["id"] for g in groups for r in g["members"]}
    independent = set()
    for decision in read_optional(inventory_directory() / "independent_reviews.json", []):
        pair = tuple(sorted((r["source"], r["source_id"]) for r in decision["members"]))
        if (len(pair) != 2 or pair[0][0] == pair[1][0] or not decision.get("evidence") or pair in independent
                or confirmed.get(pair[0]) and confirmed.get(pair[0]) == confirmed.get(pair[1])):
            raise ValueError("Invalid or contradictory independent review decision")
        independent.add(pair)
    posts = []
    for platform in SOURCES:
        def videos(stage):
            return read_optional(data / stage / f"{platform}.json", {}).get("videos", [])
        extraction = {v["source_id"]: v for v in videos("extracted")}
        sellers = {key: {normalize_text(s["name"]) for s in v["sellers"] if s["name"]}
                   for key, v in extraction.items()}
        dishes = {key: {normalize_text(food.get("name") if isinstance(food, dict) else food)
                        for _, food in observations(v)} - {None, ""}
                  for key, v in extraction.items()}
        transcripts = {v["source_id"]: normalize_text(v["transcript"]) for v in videos("transcripts")}
        for v in videos("processed"):
            key = platform, v["source_id"]
            posts.append((key, verified.get((platform,v.get("author_id"))), sellers.get(key[1],set()),
                          normalize_text(caption(v)) or "", transcripts.get(key[1]) or "",
                          dishes.get(key[1], set()), v.get("published_at")))
    pairs = []
    insufficient = 0
    for a,b in combinations(posts,2):
        if a[0][0] == b[0][0] or source and source not in (a[0][0],b[0][0]):
            continue
        group = confirmed.get(a[0])
        same = group and group == confirmed.get(b[0])
        evidence = []
        if a[1] and a[1] == b[1]:
            evidence.append("verified_creator")
        if a[2] & b[2]:
            evidence.append("shared_reported_seller")
        for idx,label in ((3,"caption"),(4,"transcript")):
            if min(len(a[idx].split()), len(b[idx].split())) >= 12 and SequenceMatcher(None,a[idx],b[idx]).ratio() >= .85:
                evidence.append("similar_"+label)
        if tuple(sorted((a[0],b[0]))) in independent:
            pairs.append(dict(members=[a[0],b[0]], status="independent", group=None, evidence=["manual review"]))
        elif same or len(evidence) >= 2 and any(e.startswith("similar_") for e in evidence):
            # Dish overlap helps reviewers prioritize a pair. It cannot establish
            # independent ownership or convert a candidate into a confirmed group.
            detail = {"shared_dishes": sorted(a[5] & b[5]), "publication_dates": [a[6], b[6]]}
            pin = json.dumps([a[:2], b[:2], sorted(a[2]), sorted(b[2]), a[3:5], b[3:5], detail],
                             ensure_ascii=False, sort_keys=True)
            pairs.append(dict(members=[a[0],b[0]], status="confirmed" if same else "potential",
                              evidence=evidence, group=group if same else None, **detail,
                              evidence_fingerprint=sha256(pin.encode()).hexdigest()))
        else:
            insufficient += 1
    return dict(pairs=pairs, insufficient_evidence_pairs=insufficient,
                confirmed_groups=len({p["group"] for p in pairs if p["group"]}))
