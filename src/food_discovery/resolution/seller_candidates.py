"""List corroborated aliases for inspection without changing resolver identities."""
import re
from itertools import combinations

from food_discovery.matching.geography import geographic_relation
from food_discovery.matching.normalization import normalize_text
from food_discovery.resolution.seller_resolver import get_address_key

HANDLE = re.compile(r"@[a-zA-Z0-9_](?:[a-zA-Z0-9_.]{0,62}[a-zA-Z0-9_])?")


def handle_evidence(seller, platform):
    names = [seller.get("name") or "", *(seller.get("business_handles") or [])]
    return [dict(reported=name, normalized=name[1:].casefold(), platform=platform,
                 attribution="reported_seller_account") for name in dict.fromkeys(names) if HANDLE.fullmatch(name)]


def candidates(sellers, parents=None):
    parents = parents or {s["location_id"]: None for s in sellers}
    rows = []
    for a,b in combinations(sellers,2):
        relation = geographic_relation(a["location_id"], b["location_id"], parents)
        if relation not in ("exact", "ancestor"):
            continue
        addresses = [
            {get_address_key({"address": address}) for address in row.get("addresses", [])} - {None}
            for row in (a, b)
        ]
        shared = addresses[0] & addresses[1]
        if (relation == "ancestor" and not shared) or (all(addresses) and not shared):
            continue
        left = normalize_text(a["name"]).replace(" ","")
        right = normalize_text(b["name"]).replace(" ","")
        ah = {h["normalized"].replace(".","").replace("_","") for h in a.get("reported_handles",[])}
        bh = {h["normalized"].replace(".","").replace("_","") for h in b.get("reported_handles",[])}
        reasons = []
        if right in ah or left in bh:
            reasons.append("reported handle corresponds to business name")
        if left == right and a["name"] != b["name"]:
            reasons.append("spelling differs only in punctuation, spacing or accents")
        if left == right and shared and relation == "ancestor":
            reasons.append("Same normalized name and full address across an inventory parent and child")
        if reasons:
            rows.append(dict(sellers=[a["seller_id"],b["seller_id"]],names=[a["name"],b["name"]],
                             status="candidate", evidence=[*reasons, f"geography: {relation}"],
                             shared_addresses=sorted(shared)))
    return rows
