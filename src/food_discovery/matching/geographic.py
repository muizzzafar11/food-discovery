"""Constant-time spherical great-circle distance between latitude/longitude pairs in degrees.
Metres indicate proximity, including co-located separate businesses. Earth is approximated by a sphere.
"""

from math import asin, cos, isfinite, radians, sin, sqrt

type Point = tuple[float | None, float | None]


def haversine_distance(lat1: float | None, lon1: float | None,
                       lat2: float | None, lon2: float | None) -> float | None:
    """Measure shortest surface arc in metres. Missing coordinates supply no evidence."""
    for value, limit in ((lat1, 90), (lat2, 90), (lon1, 180), (lon2, 180)):
        if value is not None and not -limit <= value <= limit:
            raise ValueError("Coordinate outside valid range")
    if lat1 is None or lat2 is None or lon1 is None or lon2 is None:
        return None
    a, b = radians(lat1), radians(lat2)
    h = sin((b-a)/2)**2 + cos(a)*cos(b)*sin(radians(lon2-lon1)/2)**2
    return 2 * 6_371_008.8 * asin(sqrt(min(1, h)))


def coordinates_within_distance(point1: Point | None, point2: Point | None,
                                max_distance_meters: float) -> bool | None:
    """Test an inclusive radius. Nearby branches can share coordinates."""
    if not isfinite(max_distance_meters) or max_distance_meters < 0:
        raise ValueError("Distance threshold must be finite and non-negative")
    distance = haversine_distance(*(point1 or (None, None)), *(point2 or (None, None)))
    return None if distance is None else distance <= max_distance_meters
