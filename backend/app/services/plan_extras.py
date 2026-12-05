"""Adds hotels and food from OpenStreetMap to finished plans.

Lookups are shared by the three plans. After the first failure the rest are skipped,
so a slow or missing connection never holds up the plans; the plan says why instead.
"""

from __future__ import annotations

from app.services import distances, nearby, osm

UNAVAILABLE = "Hotel and food suggestions are not available right now."
LONG_ROAD_KM = 150  # suggest food on the way for longer road trips


def _centre(points: list[dict]) -> tuple[float, float] | None:
    if not points:
        return None
    return sum(p["lat"] for p in points) / len(points), sum(p["lon"] for p in points) / len(points)


class Lookup:
    """Remembers answers and stops calling after the first failure."""

    def __init__(self):
        self.memo: dict[tuple, list] = {}
        self.failed = False

    def get(self, fn, city: dict, lat: float, lon: float, extra) -> list[dict]:
        key = (fn.__name__, round(lat, 2), round(lon, 2), extra)
        if key in self.memo:
            return self.memo[key]
        if self.failed:
            return []
        try:
            self.memo[key] = fn(city, round(lat, 3), round(lon, 3), extra)
        except osm.OsmUnavailable:
            self.failed = True
            return []
        return self.memo[key]


def add_extras(plans: list[dict], prefs: dict, look: Lookup | None = None) -> None:
    """Adds plan["hotels"], day["food"] and plan["on_the_way"] in place."""
    look = look or Lookup()
    city, days = prefs["city"], prefs["days"]
    wants_hotel = days >= 2 and "no_stay" not in prefs["needs"] and not prefs.get("stay")
    for p in plans:
        plan = p["plan"]
        stops = [s for d in plan["days"] for s in d["items"] if s["kind"] == "stop"]
        centre = _centre(stops)
        if wants_hotel and centre:
            plan["hotels"] = look.get(nearby.hotels, city, *centre, plan["totals"]["hotel"])[:5]
        if days >= 2:
            for d in plan["days"]:
                c = _centre([s for s in d["items"] if s["kind"] == "stop"])
                d["food"] = look.get(nearby.food, city, *c, prefs.get("food_pref"))[:3] if c else []
        plan["on_the_way"] = on_the_way(prefs, look)
        if look.failed:
            plan["extras_note"] = UNAVAILABLE


def on_the_way(prefs: dict, look: Lookup) -> list[dict]:
    """Food stops halfway along the road from the home city, for long trips."""
    home = prefs.get("home_city")
    km = distances.road_km(home, prefs["city_id"]) if home else None
    if not km or km < LONG_ROAD_KM or not prefs.get("home_coords"):
        return []
    hlat, hlon = prefs["home_coords"]
    c = prefs["city"]
    mid = ((hlat + c["lat"]) / 2, (hlon + c["lon"]) / 2)
    found = look.get(nearby.food, c, *mid, prefs.get("food_pref"))
    return [{**f, "where": "halfway"} for f in found[:3]]
