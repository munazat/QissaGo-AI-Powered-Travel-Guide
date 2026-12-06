"""Adds hotels and food from OpenStreetMap to finished plans.

Lookups are shared by the three plans and run side by side with a time limit, so a slow
or missing connection never holds up the plans; the plan says why instead. Lookups that
miss the limit keep running and fill the disk cache, so the next plan is quick.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait

from app.services import distances, nearby, osm

UNAVAILABLE = "Hotel and food suggestions are not available right now."
LONG_ROAD_KM = 150  # suggest food on the way for longer road trips
EXTRAS_SECONDS = 10  # longest wait for hotel and food lookups
WORKERS = 4  # lookups at once (public Overpass servers allow only a few per user)


def _centre(points: list[dict]) -> tuple[float, float] | None:
    if not points:
        return None
    return sum(p["lat"] for p in points) / len(points), sum(p["lon"] for p in points) / len(points)


class Lookup:
    """Remembers answers and stops calling after the first failure."""

    def __init__(self):
        self.memo: dict[tuple, list] = {}
        self.failed = False

    @staticmethod
    def key(fn, lat: float, lon: float, extra) -> tuple:
        return (fn.__name__, round(lat, 2), round(lon, 2), extra)

    def prefetch(self, jobs: list[tuple], seconds: float = EXTRAS_SECONDS) -> None:
        """Runs the lookups (fn, city, lat, lon, extra) side by side, waiting at most `seconds`."""
        todo = {}
        for fn, city, lat, lon, extra in jobs:
            k = self.key(fn, lat, lon, extra)
            if k not in self.memo and k not in todo:
                todo[k] = (fn, city, round(lat, 3), round(lon, 3), extra)
        if not todo or self.failed:
            return
        pool = ThreadPoolExecutor(max_workers=WORKERS)
        futures = {pool.submit(fn, *args): k for k, (fn, *args) in todo.items()}
        done, late = wait(futures, timeout=seconds)
        pool.shutdown(wait=False)  # late lookups finish in the background and fill the cache
        for f in done:
            try:
                self.memo[futures[f]] = f.result()
            except osm.OsmUnavailable:
                self.memo[futures[f]] = []
                self.failed = True
        for f in late:
            self.memo[futures[f]] = []
            self.failed = True

    def get(self, fn, city: dict, lat: float, lon: float, extra) -> list[dict]:
        key = self.key(fn, lat, lon, extra)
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
    look.prefetch(_jobs(plans, prefs, wants_hotel))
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
        found = plan.get("hotels") or any(d.get("food") for d in plan["days"])
        if look.failed and not found:  # partial results are shown without a note
            plan["extras_note"] = UNAVAILABLE


def _jobs(plans: list[dict], prefs: dict, wants_hotel: bool) -> list[tuple]:
    """Every lookup add_extras will need, so they can run together."""
    city, food_pref, jobs = prefs["city"], prefs.get("food_pref"), []
    for p in plans:
        plan = p["plan"]
        centre = _centre([s for d in plan["days"] for s in d["items"] if s["kind"] == "stop"])
        if wants_hotel and centre:
            jobs.append((nearby.hotels, city, *centre, plan["totals"]["hotel"]))
        if prefs["days"] >= 2:
            for d in plan["days"]:
                c = _centre([s for s in d["items"] if s["kind"] == "stop"])
                if c:
                    jobs.append((nearby.food, city, *c, food_pref))
    mid = _halfway(prefs)
    if mid:
        jobs.append((nearby.food, city, *mid, food_pref))
    return jobs


def _halfway(prefs: dict) -> tuple[float, float] | None:
    """Middle of the road from the home city, for long trips."""
    home = prefs.get("home_city")
    km = distances.road_km(home, prefs["city_id"]) if home else None
    if not km or km < LONG_ROAD_KM or not prefs.get("home_coords"):
        return None
    hlat, hlon = prefs["home_coords"]
    c = prefs["city"]
    return (hlat + c["lat"]) / 2, (hlon + c["lon"]) / 2


def on_the_way(prefs: dict, look: Lookup) -> list[dict]:
    """Food stops halfway along the road from the home city, for long trips."""
    mid = _halfway(prefs)
    if not mid:
        return []
    found = look.get(nearby.food, prefs["city"], *mid, prefs.get("food_pref"))
    return [{**f, "where": "halfway"} for f in found[:3]]
