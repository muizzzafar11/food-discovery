"""Compare inventory geography without changing reported locality or branch identity."""


def ancestry(location_id, parents):
    result = []
    while location_id is not None and location_id in parents and location_id not in result:
        result.append(location_id)
        location_id = parents[location_id]
    return tuple(result)


def geographic_relation(left, right, parents):
    """Sibling localities and broad common ancestors provide no branch evidence."""
    if not left or not right or left not in parents or right not in parents:
        return "unknown"
    if left == right:
        return "exact"
    if left in ancestry(right, parents)[1:] or right in ancestry(left, parents)[1:]:
        return "ancestor"
    return "different"
