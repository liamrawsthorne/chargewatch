"""Which of Scotland's 32 council areas a charger is in.

Boundaries: ONS Local Authority Districts (December 2024), ultra-generalised,
Scottish areas only. Because the outlines are simplified and clipped to the
coast, a charger on a pier or seafront can fall just outside every shape; those
go to the council with the nearest boundary point, if it's within 10 km.
"""

import json
import os

from .geo import distance_m, point_in_polygon

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "scottish-councils.geojson")

# Everyday names for the ONS ones.
NAMES = {
    "City of Edinburgh": "Edinburgh",
    "Glasgow City": "Glasgow",
    "Aberdeen City": "Aberdeen",
    "Dundee City": "Dundee",
    "Na h-Eileanan Siar": "Western Isles",
    "Orkney Islands": "Orkney",
    "Shetland Islands": "Shetland",
}


class Councils:
    def __init__(self, path=PATH):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.areas = []
        for f in data["features"]:
            g = f["geometry"]
            polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
            rings = [poly for poly in polys]
            xs = [x for poly in polys for x, _ in poly[0]]
            ys = [y for poly in polys for _, y in poly[0]]
            name = f["properties"]["LAD24NM"]
            self.areas.append({
                "name": NAMES.get(name, name),
                "polys": rings,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
            })
        self.cache = {}

    def _inside(self, area, lon, lat):
        x0, y0, x1, y1 = area["bbox"]
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            return False
        for poly in area["polys"]:
            if point_in_polygon(lon, lat, poly[0]) and not any(point_in_polygon(lon, lat, hole) for hole in poly[1:]):
                return True
        return False

    def lookup(self, lat, lon):
        if lat is None or lon is None:
            return None
        key = (round(lat, 4), round(lon, 4))
        if key in self.cache:
            return self.cache[key]
        found = next((a["name"] for a in self.areas if self._inside(a, lon, lat)), None)
        if found is None:
            best, best_d = None, 10_000
            for a in self.areas:
                x0, y0, x1, y1 = a["bbox"]
                if not (x0 - 0.2 <= lon <= x1 + 0.2 and y0 - 0.1 <= lat <= y1 + 0.1):
                    continue
                for poly in a["polys"]:
                    for x, y in poly[0]:
                        d = distance_m(lat, lon, y, x)
                        if d < best_d:
                            best, best_d = a["name"], d
            found = best
        self.cache[key] = found
        return found
