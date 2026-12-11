"""Small geometry helpers. Coordinates are decimal degrees (WGS84)."""

import math

EARTH_RADIUS_M = 6_371_000

# A rough outline of Scotland as (longitude, latitude), used to keep only Scottish
# chargers when a feed covers the whole UK. It follows the border from the Solway
# to Berwick and keeps Northern Ireland and the Isle of Man out. It is generous at
# sea, which doesn't matter for chargers.
SCOTLAND = [
    (-5.25, 54.55), (-4.40, 54.62), (-3.60, 54.85), (-3.05, 54.97), (-2.85, 55.05),
    (-2.58, 55.20), (-2.25, 55.33), (-2.17, 55.45), (-2.20, 55.62), (-2.03, 55.81),
    (-1.50, 55.95), (-0.40, 57.80), (-0.40, 61.10), (-9.50, 61.10), (-9.50, 56.00),
    (-6.60, 55.60), (-5.90, 55.35),
]


def distance_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, h)))


def point_in_polygon(x, y, polygon):
    """Ray casting. polygon is a list of (x, y); here x is longitude and y latitude."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def in_scotland(lat, lon):
    return point_in_polygon(lon, lat, SCOTLAND)
