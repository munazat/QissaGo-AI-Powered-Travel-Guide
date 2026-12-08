"""Adds hotels and food from OpenStreetMap to finished plans.

Lookups are shared by the three plans and run side by side with a time limit, so a slow
or missing connection never holds up the plans; the plan says why instead. Lookups that
miss the limit keep running and fill the disk cache, so the next plan is quick.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait

from app.agents import costs
from app.agents.budget import leg_rate, trip_totals
from app.agents.enrichment import EnrichmentAgent
from app.agents.scheduling import DAY_LIMIT, LUNCH_MIN, add_ends, brk, hm_to_min, layout_day, min_to_hm
from app.agents.validator import pick_meal, problems
from app.services import distances, nearby, osm
from app.services.geo import directions_link
from app.services.plan_text import directions

UNAVAILABLE = "Hotel and food suggestions are not available right now."
LONG_ROAD_KM = 150  # suggest food on the way for longer road trips
LATE_LUNCH = 15 * 60  # free time that starts before this can hold lunch
DINNER_MIN = 60
LAST_DINNER = 22 * 60  # no dinner suggestion after a place that ends later than this
DINNER_FROM = 17 * 60  # a meal after the last place before this is lunch (if the day has none), not dinner
LUNCH_FROM = 11 * 60 + 30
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


def food_point(day: dict) -> dict | None:
    """Where the day's food is searched: the place visited just before lunch (just after,
    when lunch comes first), or the middle of the day's places when there is no lunch break."""
    items = day["items"]
    lunch = next((i for i, it in enumerate(items) if it.get("type") == "lunch"), None)
    if lunch is not None:
        before = [it for it in items[:lunch] if it["kind"] == "stop"]
        after = [it for it in items[lunch + 1 :] if it["kind"] == "stop"]
        if before or after:
            return (before or after)[-1 if before else 0]
    c = _centre([s for s in items if s["kind"] == "stop"])
    return {"lat": c[0], "lon": c[1], "name": ""} if c else None


def lunch_from_free_time(day: dict) -> None:
    """A day without a lunch break: the first part of early-afternoon free time becomes lunch."""
    items = day["items"]
    if any(it.get("type") == "lunch" for it in items):
        return
    for i, it in enumerate(items):
        start, end = hm_to_min(it.get("start") or "0:0"), hm_to_min(it.get("end") or "0:0")
        if it.get("type") == "rest" and start < LATE_LUNCH and end - start >= LUNCH_MIN + 15:
            items.insert(i, brk("lunch", "Lunch", start, start + LUNCH_MIN))
            it["start"] = min_to_hm(start + LUNCH_MIN)
            return


def _last_stop(day: dict) -> dict | None:
    stops = [it for it in day["items"] if it["kind"] == "stop"]
    if not stops or hm_to_min(stops[-1]["end"]) > LAST_DINNER:
        return None
    return stops[-1]


def after_last_meal(day: dict) -> str:
    """Which meal fits right after the last place: "dinner" in the evening, "lunch" around midday
    when the day has no lunch yet, else "" (no "dinner" at 10:30 in the morning)."""
    last = _last_stop(day)
    if not last:
        return ""
    end = hm_to_min(last["end"])
    if end >= DINNER_FROM:
        return "dinner"
    has_lunch = any(it.get("type") == "lunch" for it in day["items"])
    return "lunch" if LUNCH_FROM <= end < DINNER_FROM and not has_lunch else ""


def add_dinner(day: dict, place: dict, size: int) -> None:
    """A meal near the last place, right after it: dinner in the evening, lunch around midday.
    The trip back to the hotel moves after it."""
    kind = after_last_meal(day)
    if not kind:
        return
    last = _last_stop(day)
    items = day["items"]
    at = items.index(last) + 1
    start = hm_to_min(last["end"])
    length = DINNER_MIN if kind == "dinner" else LUNCH_MIN
    scheduled = [
        item for item in items[at:] if (item["kind"] == "return" or item.get("journey_return")) and item.get("start")
    ]
    window = day.get("visit_window")
    if window:
        local_return = sum(
            hm_to_min(item["end"]) - hm_to_min(item["start"]) for item in scheduled if item["kind"] == "return"
        )
        if start + length + local_return > window[1]:
            return
    dinner = brk(kind, f"{kind.title()} at {place['name']}", start, start + length)
    _meal(dinner, place, last["name"], size)
    items.insert(at, dinner)
    departure = start + length
    for item in scheduled:
        back = hm_to_min(item["end"]) - hm_to_min(item["start"])
        item["start"] = min_to_hm(departure)
        departure += back
        item["end"] = min_to_hm(departure)


def _meal(item: dict, place: dict, near: str, size: int) -> None:
    """Names the restaurant on a lunch break or road trip, with its estimated cost for the group."""
    item["place"] = place
    item["near"] = near
    item["meal_cost"] = place.get("meal_pp", 0) * size  # estimate, like the place price


def stay_at(plan: dict, hotel: dict, prefs: dict) -> None:
    """Use a suggested hotel when its route fits the stops, travel windows and budget."""
    if hotel.get("lat") is None or hotel.get("lon") is None:
        return
    city, rate, cars = prefs["city"], leg_rate(prefs), costs.cars(prefs["size"])
    days = list(plan["days"])
    updated = []
    for i, day in enumerate(days):
        stops = [item for item in day["items"] if item["kind"] == "stop"]
        known_origin = not day.get("linked_origin") and any(
            item["kind"] in ("start", "return") for item in day["items"]
        )
        if not stops or known_origin:
            continue
        start, limit = day.get("visit_window", (hm_to_min(stops[0]["start"]), DAY_LIMIT))
        travel = [item for item in day["items"] if item["kind"] == "travel"]
        arrivals = [item for item in travel if not item.get("journey_return")]
        departures = [item for item in travel if item.get("journey_return")]
        overnight = hotel if i < len(days) - 1 and not departures else None
        items, dropped = layout_day(stops, day["weather"], min_to_hm(start), rate, cars, city, hotel, limit)
        if dropped:
            return
        items = add_ends(items, hotel, overnight, rate, cars, city, min_to_hm(start))
        leave = hm_to_min(items[-1]["end"])
        if (overnight and items[-1]["kind"] != "return") or leave > limit:
            return
        departures = [
            {**item, "start": min_to_hm(leave), "end": min_to_hm(leave + item["leg"]["minutes"])} for item in departures
        ]
        local_items = [*arrivals, *items]
        if problems({"items": local_items}, prefs["stops_per_day"]):
            return
        candidate = {**day, "items": [*local_items, *departures]}
        candidate.pop("linked_origin", None)
        for item in items:
            if item["kind"] in ("start", "return"):
                item.update(place=hotel, hotel=True, priced=True)
        days[i] = candidate
        updated.append(candidate)
    if not updated:
        return
    totals = trip_totals(days, prefs, plan["totals"]["hotel"])
    if totals["total"] > max(plan["totals"]["total"], prefs["budget"]):
        return
    EnrichmentAgent().run({"prefs": prefs, "schedules": {"hotel": {"days": updated}}})
    for day in updated:
        if day.get("journey_origin") or day.get("journey_end"):
            points = [(it["lat"], it["lon"]) for it in day["items"] if it["kind"] in ("start", "stop", "return")]
            if day.get("journey_origin"):
                points.insert(0, tuple(day["journey_origin"]))
            if day.get("journey_end"):
                points.append(tuple(day["journey_end"]))
            day["route_url"] = directions_link(points)
        lunch_from_free_time(day)
    plan.update(days=days, totals=totals, hotel_pick=hotel)
    plan["stats"]["km"] = round(sum(day["km"] for day in days), 1)


def add_extras(plans: list[dict], prefs: dict, look: Lookup | None = None) -> None:
    """Adds plan["hotels"], day["food"], plan["on_the_way"] in place, and names a restaurant
    for each lunch break and for the road trip to the city."""
    look = look or Lookup()
    city, days = prefs["city"], prefs["days"]
    wants_hotel = days >= 2 and "no_stay" not in prefs["needs"] and not prefs.get("stay")
    wants_food = prefs.get("include_food") is not False
    for p in plans:
        for d in p["plan"]["days"]:
            lunch_from_free_time(d)
    look.prefetch(_jobs(plans, prefs, wants_hotel, wants_food))
    for p in plans:
        plan = p["plan"]
        stops = [s for d in plan["days"] for s in d["items"] if s["kind"] == "stop"]
        centre = _centre(stops)
        if wants_hotel and centre:
            tier = plan["totals"]["hotel"]
            plan["hotels"] = look.get(nearby.hotels, city, *centre, tier)[:5]
            if not plan["hotels"] and not look.failed:
                plan["hotels"] = look.get(nearby.hotels, city, *centre, None)[:5]
                found_any = (
                    f"No {tier} hotels are listed on the map nearby, so other places to stay are shown."
                    if plan["hotels"]
                    else "No hotels are listed on the map near these places. The stay cost is a city average."
                )
                plan.setdefault("fit_notes", []).append(found_any)
            if plan["hotels"]:
                stay_at(plan, plan["hotels"][0], prefs)
        if not wants_food:  # only places: no restaurants named
            for d in plan["days"]:
                d["food"] = []
            plan["on_the_way"] = []
            if look.failed and not plan.get("hotels") and wants_hotel:
                plan["extras_note"] = UNAVAILABLE
            _rewrite_directions(plan)
            continue
        for d in plan["days"]:
            at = food_point(d)
            found = look.get(nearby.food, city, at["lat"], at["lon"], prefs.get("food_pref")) if at else []
            d["food"] = [f for f in found if pick_meal([f], at)][:3]
            lunch = next((it for it in d["items"] if it.get("type") == "lunch"), None)
            if lunch and d["food"]:
                _meal(lunch, d["food"][0], at.get("name", ""), prefs["size"])
                lunch["title"] = f"Lunch at {d['food'][0]['name']}"
            last = _last_stop(d)
            if last:
                taken = {lunch["place"]["name"]} if lunch and "place" in lunch else set()
                options = look.get(nearby.food, city, last["lat"], last["lon"], prefs.get("food_pref"))
                pick = pick_meal(options, last, taken)
                if pick:
                    add_dinner(d, pick, prefs["size"])
        plan["on_the_way"] = on_the_way(prefs, look)
        first = plan["days"][0]["items"][0] if plan["days"] and plan["days"][0]["items"] else None
        if plan["on_the_way"] and first and first["kind"] == "travel":  # a meal stop on the road trip
            _meal(first, plan["on_the_way"][0], plan["on_the_way"][0]["where"], prefs["size"])
        _rewrite_directions(plan)
        found = plan.get("hotels") or any(d.get("food") for d in plan["days"])
        if look.failed and not found:  # partial results are shown without a note
            plan["extras_note"] = UNAVAILABLE
        preference = prefs.get("food_pref")
        if preference and preference != "anything":
            meals = [
                item["place"]
                for day in plan["days"]
                for item in day["items"]
                if item.get("type") in ("lunch", "dinner") and item.get("place")
            ]
            suggestions = meals + plan["on_the_way"] + [food for day in plan["days"] for food in day["food"]]
            if not suggestions or any(not nearby.matches(food, preference) for food in suggestions):
                note = f"Some stops have limited map results for {preference}. Other meal options may be shown."
                plan.setdefault("fit_notes", []).append(note)


def _rewrite_directions(plan: dict) -> None:
    """The directions must name the hotel chosen here, not the starting point used before."""
    for day in plan["days"]:
        day["directions"] = directions(day)


def _jobs(plans: list[dict], prefs: dict, wants_hotel: bool, wants_food: bool = True) -> list[tuple]:
    """Every lookup add_extras will need, so they can run together."""
    city, food_pref, jobs = prefs["city"], prefs.get("food_pref"), []
    for p in plans:
        plan = p["plan"]
        centre = _centre([s for d in plan["days"] for s in d["items"] if s["kind"] == "stop"])
        if wants_hotel and centre:
            jobs.append((nearby.hotels, city, *centre, plan["totals"]["hotel"]))
        if not wants_food:
            continue
        for d in plan["days"]:
            at = food_point(d)
            if at:
                jobs.append((nearby.food, city, at["lat"], at["lon"], food_pref))
            last = _last_stop(d)
            if last:
                jobs.append((nearby.food, city, last["lat"], last["lon"], food_pref))
    way = prefs.get("way_city")
    if not wants_food:
        return jobs
    if _halfway(prefs) and way:
        jobs.append((nearby.food, way, way["lat"], way["lon"], food_pref))
    elif _halfway(prefs):
        jobs.append((nearby.food, city, *_halfway(prefs), food_pref))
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
    """Food stops on the road from the home city, for long trips: in a city on the way
    when there is one, else around the halfway point."""
    mid = _halfway(prefs)
    if not mid:
        return []
    way = prefs.get("way_city")
    if way:
        found = look.get(nearby.food, way, way["lat"], way["lon"], prefs.get("food_pref"))
        found = [f for f in found if pick_meal([f], way)]
        return [{**f, "where": f"in {way['name']}"} for f in found[:3]]
    found = look.get(nearby.food, prefs["city"], *mid, prefs.get("food_pref"))
    found = [f for f in found if pick_meal([f], {"lat": mid[0], "lon": mid[1]})]
    return [{**f, "where": "halfway"} for f in found[:3]]
