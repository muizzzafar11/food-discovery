"""Source-local provider mention evidence. Account IDs never identify seller branches."""
import re
import unicodedata

from food_discovery.resolution.seller_candidates import HANDLE


def key(text):
    return unicodedata.normalize("NFC", text).casefold()


def mentions(platform, row):
    raw = row.get("raw") or {}
    field = "detailedMentions" if platform == "tiktok" else "mentions"
    entries = raw.get(field) if platform in ("instagram","tiktok") else None
    result = []
    for entry in entries if isinstance(entries,list) else ():
        if isinstance(entry,str) and platform == "instagram":
            entry = {"name":entry}
        if not isinstance(entry,dict):
            continue
        username = entry.get("name")
        if not isinstance(username,str) or not HANDLE.fullmatch("@"+username):
            username = None
        display = entry.get("nickName")
        display = display if isinstance(display,str) and 0 < len(display) <= 100 else None
        external = entry.get("id")
        external = str(external) if type(external) in (int,str) and str(external).isascii() and str(external).isdigit() else None
        if not any((username,display,external)):
            continue
        reported = None
        for label in (display,username):
            if label and (m := re.search(r"(?<!\w)@"+re.escape(label)+r"(?![\w.])",row.get("description") or "",re.I)):
                reported = m[0]
                break
        item = dict(platform=platform,external_id=external,username=username,display_name=display,
                    reported_mention=reported,origin=field)
        if item not in result:
            result.append(item)
    return result


def recover_handles(video, row, previous, issues):
    written = " ".join(row.get(k) or "" for k in ("title","description"))
    metadata = row.get("account_mentions",[])
    literal = written
    for m in metadata:
        if m["reported_mention"] and " " in m["reported_mention"]:
            literal = literal.replace(m["reported_mention"]," ")
    tokens = {key(m[0].rstrip(".")) for m in re.finditer(r"(?<![\w@])@[\w.]+",literal) if HANDLE.fullmatch(m[0].rstrip("."))}
    for i,seller in enumerate(video["sellers"]):
        kept = []
        for value in seller.get("business_handles",[]):
            matches = [m for m in metadata if key(value) in {
                key("@"+m["username"]) if m["username"] else None,
                key(m["reported_mention"]) if m["reported_mention"] else None,
                m["external_id"]}]
            accounts = {(m["external_id"],m["username"]) for m in matches}
            if len(accounts)==1 and matches[0]["username"]:
                supported = "@"+matches[0]["username"]
            elif not matches and HANDLE.fullmatch(value) and key(value) in tokens:
                supported = value
            else:
                issues.append(dict(seller_index=i,field="business_handles",rejected=value if HANDLE.fullmatch(value) and len(value)<=32 and not re.search(r"[A-Za-z0-9]{24}", value) else "[redacted]",
                                   reason="unsupported or ambiguous account",written_mentions=sorted(tokens),
                                   structured_usernames=[m["username"] for m in metadata if m["username"]],
                                   structured_match=bool(matches)))
                continue
            if supported not in kept:
                kept.append(supported)
        if "business_handles" in seller:
            seller["business_handles"] = kept
        recovered = any(issue["seller_index"] == i for issue in issues)
        if recovered or kept:
            name = seller.get("name") or ""
            independent = re.sub(r"@[\w.]+", " ", literal)
            independent += " " + (row.get("transcript") or "")
            if not name or name.startswith("@") or (recovered and key(name) not in key(independent)):
                raise ValueError("Account evidence lacks independently named seller")
            if kept and metadata and not seller.get("address") and not seller.get("food_items") and key(name) not in key(independent):
                raise ValueError("Tagged account alone cannot establish seller identity")
    if issues:
        def associations(record):
            return {(s.get("name"), s.get("address"), key(h))
                    for s in record.get("sellers", []) for h in s.get("business_handles", [])}
        if associations(previous) - associations(video):
            raise ValueError("Handle recovery would discard prior account evidence")


def candidate_accounts(platform, row):
    """Return tagged accounts with usable usernames, independently of extraction output."""
    if platform not in ("tiktok", "instagram"):
        return []
    expected = "detailedMentions" if platform == "tiktok" else "mentions"
    stored = row.get("account_mentions")
    candidates = stored if isinstance(stored, list) else mentions(platform, row)
    result = []
    for item in candidates:
        if not isinstance(item, dict) or item.get("platform") != platform or item.get("origin") != expected:
            continue
        username = item.get("username")
        if not isinstance(username, str) or not HANDLE.fullmatch("@" + username):
            continue
        candidate = {k: item.get(k) for k in ("platform", "external_id", "username", "display_name",
                                             "reported_mention", "origin")}
        if any(value is not None and not isinstance(value, str) for value in candidate.values()):
            continue
        if candidate not in result:
            result.append(candidate)
    return result
