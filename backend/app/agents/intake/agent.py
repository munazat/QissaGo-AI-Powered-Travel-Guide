"""Intake agent (planning side): turns confirmed TripPreferences into the plan settings
every other agent uses. The chat side of intake lives in conversation.py."""

from __future__ import annotations

from app.agents import costs
from app.agents.base import Agent
from app.schemas.preferences import TripPreferences
from app.services import distances
from app.services.geo import haversine_km

IN_CITY_KM = 40  # same as services/location.py

PACE = {
    "relaxed": {"stops": 3, "start": "10:00"},
    "balanced": {"stops": 4, "start": "09:00"},
    "packed": {"stops": 5, "start": "08:30"},
}


def _near_city(cat, city_id: str, lat: float, lon: float) -> bool:
    c = cat.cities[city_id]
    return haversine_km(lat, lon, c["lat"], c["lon"]) <= IN_CITY_KM


def stay_point(prefs: TripPreferences, cat) -> dict | None:
    """Where the travellers sleep, if known and inside the trip city."""
    if (
        prefs.stay_lat is None
        or prefs.stay_lon is None
        or not _near_city(cat, prefs.city, prefs.stay_lat, prefs.stay_lon)
    ):
        return None
    return {"name": prefs.stay_name or "Hotel", "lat": prefs.stay_lat, "lon": prefs.stay_lon}


def start_point(prefs: TripPreferences, cat) -> dict | None:
    """The user's current location, when they are already in the trip city."""
    if prefs.current_lat is None or prefs.current_lon is None:
        return None
    if not _near_city(cat, prefs.city, prefs.current_lat, prefs.current_lon):
        return None
    return {"name": "Your location", "lat": prefs.current_lat, "lon": prefs.current_lon}


WAY_DETOUR = 1.10  # a meal-stop city may add at most 10% to the road distance


def way_city(cat, home: str, dest: str) -> dict | None:
    """A city on the road between home and the destination, closest to halfway (for a meal stop).
    Only cities where road_km(home, C) + road_km(C, dest) is within 10% of road_km(home, dest)."""
    direct = distances.road_km(home, dest)
    if not direct:
        return None
    best, best_gap = None, None
    for cid, c in cat.cities.items():
        if cid in (home, dest):
            continue
        d1, d2 = distances.road_km(home, cid), distances.road_km(cid, dest)
        if d1 is None or d2 is None or d1 + d2 > WAY_DETOUR * direct:
            continue
        if min(d1, d2) < 0.2 * direct:  # not at either end
            continue
        gap = abs(d1 - d2)
        if best_gap is None or gap < best_gap:
            best, best_gap = c, gap
    return best


class IntakeAgent(Agent):
    name = "Intake Agent"
    role = "Checks the trip details and sets the daily rhythm"

    def run(self, state: dict) -> str:
        prefs: TripPreferences = state["request"]
        cat = state["catalog"]
        missing = prefs.missing()
        if missing:
            raise ValueError(f"Missing trip details: {', '.join(missing)}")
        if prefs.city not in cat.cities:
            raise ValueError(f"Unknown city '{prefs.city}'")
        if not cat.pois(prefs.city):
            raise ValueError(f"Sorry, there are no places for {cat.cities[prefs.city]['name']} yet")
        pace = PACE[prefs.pace]
        stops = pace["stops"]
        start = pace["start"]
        if "elderly" in prefs.needs or "kids" in prefs.needs:
            stops = min(stops, 3)
        if "late_start" in prefs.needs:
            start = "11:00"
        valid = set(cat.interests)
        state["prefs"] = {
            "city": cat.cities[prefs.city],
            "city_id": prefs.city,
            "days": prefs.days,
            "start_date": prefs.start_date,
            "budget": prefs.budget,
            "group_type": prefs.group_type,
            "size": prefs.size(),
            "interests": [i for i in prefs.interests if i in valid],
            "exclusions": [i for i in prefs.exclusions if i in valid],
            "excluded_places": set(prefs.excluded_places),
            "preferred_places": set(prefs.preferred_places),
            "pace": prefs.pace,
            "stops_per_day": stops,
            "day_start": start,
            "needs": set(prefs.needs),
            "traveller_type": prefs.traveller_type,
            "home_city": prefs.home_city
            if prefs.home_city in cat.cities and prefs.home_city != prefs.city and prefs.include_travel is not False
            else None,
            "travel_mode": prefs.travel_mode,
            "end_city": prefs.end_city if prefs.end_city in cat.cities and prefs.include_travel is not False else None,
            "budget_scope": prefs.budget_scope or "all",
            "hotel_tier": prefs.hotel_tier,
            "food_pref": prefs.food_pref,
            "include_travel": prefs.include_travel,
            "include_fuel": prefs.include_fuel,
            "include_stay": prefs.include_stay,
            "include_food": prefs.include_food,
            "fuel_type": prefs.fuel_type or "petrol",
            "city_rates": {cid: city["transport_per_km"] for cid, city in cat.cities.items()},
            "city_names": {cid: c["name"] for cid, c in cat.cities.items()},
            "stay": stay_point(prefs, cat),
            "start_point": start_point(prefs, cat),
        }
        p = state["prefs"]
        fuel_counted = prefs.include_fuel is not False
        p["local_rate"] = costs.local_rate(p["city"], prefs.travel_mode, p["fuel_type"], fuel_counted)
        home = state["prefs"]["home_city"]
        if home:
            state["prefs"]["home_coords"] = (cat.cities[home]["lat"], cat.cities[home]["lon"])
            state["prefs"]["way_city"] = way_city(cat, home, prefs.city)
            hours = distances.road_hours(home, prefs.city)
            if hours:
                p["drive_minutes"] = round(hours * 60)  # one way; the schedule leaves time for it
        p = state["prefs"]
        if end_city := p["end_city"]:
            p["return_drive_minutes"] = round((distances.road_hours(prefs.city, end_city) or 0) * 60)
        if (transfers := state.get("transfer_minutes")) is not None:
            p["arrival_drive_minutes"], p["return_drive_minutes"] = transfers
        return (
            f"{p['city']['name']}, {p['days']} days, {p['size']} travellers, Rs {p['budget']:,}, "
            f"{p['pace']} pace ({stops} stops a day from {start})."
        )
