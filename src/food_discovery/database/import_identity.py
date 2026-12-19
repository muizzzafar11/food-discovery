"""Translate resolver IDs into durable seller and branch IDs using source evidence."""
from collections import Counter, defaultdict

from food_discovery.database.import_artifacts import InvalidBatch
from food_discovery.mapping.inventory_mapper import normalize
from food_discovery.resolution.seller_resolver import get_address_key, get_seller_key


def evidence_key(seller):
    """Identify a source-local mention using the resolver key and its reported dishes."""
    key = get_seller_key(seller)
    dishes = tuple(sorted(filter(None, (normalize(food["name"] if isinstance(food, dict) else food) for food in seller["food_items"]))))
    return (key, dishes) if key else None


def previous_mentions(db, source_id):
    """Read the source's previous evidence before updating any position in its extraction."""
    return list(db.execute("""
        SELECT m.seller_id, m.seller_location_id, m.reported_name AS name,
               m.identity_conflict, m.conflicting_resolver_id,
               m.reported_address AS address, jsonb_build_object('location_id', m.geography_id) AS mapped_location,
               ARRAY(SELECT f.reported_name FROM food_observations f
                     WHERE f.seller_mention_id = m.id ORDER BY f.position) AS food_items
        FROM seller_mentions m WHERE m.source_content_id = %s
    """, (source_id,)))


def continuity(current, previous, resolvers):
    """Carry exact address evidence or a unique source-local mention with unchanged dish evidence."""
    def anchor(seller):
        return evidence_key(seller), get_address_key(seller)

    old_anchors = defaultdict(list)
    old_evidence = defaultdict(list)
    previous_conflicts = set()
    for seller in previous:
        key, address = anchor(seller)
        old_anchors[get_seller_key(seller), address].append(seller)
        old_evidence[key].append(seller)
        if seller["identity_conflict"]:
            previous_conflicts.add((key, address, seller["conflicting_resolver_id"]))

    new_anchors = Counter((get_seller_key(row), get_address_key(row)) for row in current)
    new_evidence = Counter(evidence_key(seller) for seller in current)
    matches = {}
    conflicts = set()
    for position, seller in enumerate(current):
        key, address = anchor(seller)
        if key is None:
            continue
        if (key, address, resolvers.get(position)) in previous_conflicts:
            conflicts.add(position)
            continue
        address_anchor = key[0], address
        same = old_anchors[address_anchor]
        if address and len(same) == new_anchors[address_anchor] == 1:
            prior = same[0]
        elif key[1] and len(old_evidence[key]) == new_evidence[key] == 1:
            prior = old_evidence[key][0]
            if address and get_address_key(prior) not in (None, address):
                if prior["seller_id"]:
                    conflicts.add(position)
                continue
        else:
            # A formerly linked city-only mention cannot choose between newly split candidates.
            if address and key[1] and any(row["seller_id"] and not get_address_key(row) for row in old_evidence[key]):
                if len(old_evidence[key]) > 1 or new_evidence[key] > 1:
                    conflicts.add(position)
            continue
        if prior["seller_id"]:
            matches[position] = prior
    return matches, conflicts


def group_identity(group, members, videos):
    geography = group["location_id"]
    addresses = {get_address_key({"address": address}) for address in group["addresses"]} - {None}
    identity = normalize(group["name"]), geography
    for key, position in members:
        row = videos[key]["sellers"][position]
        address = get_address_key(row)
        if get_seller_key(row) != identity or (address and address not in addresses):
            raise InvalidBatch("Resolver group disagrees with its source mentions.")
    return identity, addresses


def resolve_groups(db, groups, by_resolver, videos, matches, conflicts):
    """Plan all assignments before writing so competing groups cannot claim a seller by order."""
    planned = {}
    claimed_addresses = defaultdict(set)
    for resolver, members in by_resolver.items():
        identity, addresses = group_identity(groups[resolver], members, videos)
        geography = identity[1]
        existing = db.execute("SELECT seller_id FROM resolver_seller_links WHERE resolver_id = %s", (resolver,)).fetchone()
        known = existing["seller_id"] if existing else None
        candidates = {matches[member]["seller_id"] for member in members if member in matches}
        if addresses:
            exact = db.execute("""
                SELECT b.seller_id FROM seller_locations b JOIN sellers s ON s.id = b.seller_id
                WHERE s.normalized_name = %s AND b.geography_id = %s AND b.address_key = ANY(%s)
            """, (*identity, list(addresses)))
            candidates.update(row["seller_id"] for row in exact)
        if known:
            candidates.add(known)
        seller_id = next(iter(candidates)) if len(candidates) == 1 else None
        conflict = len(candidates) > 1 or any(member in conflicts for member in members)
        if not known and seller_id and addresses:
            known_addresses = {
                row["address_key"] for row in db.execute(
                    "SELECT address_key FROM seller_locations WHERE seller_id = %s AND geography_id = %s",
                    (seller_id, geography),
                )
            }
            conflict |= bool(known_addresses and not known_addresses & addresses)
            if not conflict and not known_addresses:
                claimed_addresses[seller_id].update(addresses)
        planned[resolver] = seller_id, identity, conflict, bool(known)

    return {
        resolver: (seller_id, identity, conflict or
                   (not known and seller_id is not None and len(claimed_addresses[seller_id]) > 1))
        for resolver, (seller_id, identity, conflict, known) in planned.items()
    }


def plan_sellers(db, sources, videos, groups, assignments, by_resolver):
    """Shared source-local continuity and resolver planning for preview and import."""
    matches, conflicts, touched = {}, set(), set()
    for key, source_id in sources.items():
        if source_id is None:
            continue
        current = videos[key]["sellers"]
        prior = previous_mentions(db, source_id)
        known_resolvers = {position: assignments.get((key, position)) for position in range(len(current))}
        carried, disputed = continuity(current, prior, known_resolvers)
        matches.update({(key, pos): row for pos, row in carried.items()})
        conflicts.update((key, pos) for pos in disputed)
        touched.update(row["seller_location_id"] for row in prior if row["seller_location_id"])

    planned = resolve_groups(db, groups, by_resolver, videos, matches, conflicts)
    for resolver, (_, _, conflict) in planned.items():
        if conflict:
            conflicts.update(by_resolver[resolver])
    return matches, conflicts, touched, planned


def target_seller(member, assignments, matches, conflicts, sellers):
    if member in conflicts:
        return None
    if member not in assignments and member in matches:
        return matches[member]["seller_id"]
    return sellers.get(assignments.get(member))
