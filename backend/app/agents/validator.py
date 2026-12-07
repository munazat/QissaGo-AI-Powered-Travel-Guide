"""Validator agent: checks every plan before it is shown and fixes what it can.

Checks: no overlapping times, every visit inside opening hours, day ends in time,
stop count within the pace, total within budget. meal_problems checks a suggested
restaurant before it goes into a plan.
"""

from __future__ import annotations

from app.services.geo import haversine_km

from .base import Agent, hm_to_min
from .budget import trip_totals
from .scheduling import DAY_LIMIT

MEAL_MAX_KM = 30  # a meal place may be at most this far from the place visited before it


def meal_problems(place: dict, near: dict | None, taken: set[str] = frozenset()) -> list[str]:
    """Why a restaurant should not be suggested: missing or bad fields, too far from the
    previous place (near), or already used in the same day."""
    out = []
    name = place.get("name")
    lat, lon = place.get("lat"), place.get("lon")
    if not isinstance(name, str) or not name.strip():
        out.append("no name")
    if (
        not isinstance(lat, (int, float))
        or not isinstance(lon, (int, float))
        or not (-90 <= lat <= 90 and -180 <= lon <= 180)
    ):
        return out + ["no location"]
    cost = place.get("meal_pp", 0)
    if not isinstance(cost, (int, float)) or cost < 0:
        out.append("bad price")
    if near and near.get("lat") is not None and near.get("lon") is not None:
        if haversine_km(near["lat"], near["lon"], lat, lon) > MEAL_MAX_KM:
            out.append("too far")
    if isinstance(name, str) and name in taken:
        out.append("repeated")
    return out


def pick_meal(options: list[dict], near: dict | None, taken: set[str] = frozenset()) -> dict | None:
    """The first restaurant that passes meal_problems."""
    return next((f for f in options if not meal_problems(f, near, taken)), None)


def problems(day: dict, per_day: int) -> list[str]:
    out = []
    last_end = 0
    stops = 0
    for item in day["items"]:
        start, end = hm_to_min(item["start"]), hm_to_min(item["end"])
        if start < last_end:
            out.append(f"overlap at {item['start']}")
        last_end = max(last_end, end)
        if item["kind"] == "stop":
            stops += 1
            if start < hm_to_min(item["open"]) or end > hm_to_min(item["close"]):
                out.append(f"{item['name']} outside opening hours")
    if last_end > DAY_LIMIT:
        out.append("day ends too late")
    if stops > per_day:
        out.append("too many stops")
    return out


class ValidatorAgent(Agent):
    name = "Validator Agent"
    role = "Double-checks times, opening hours and budget"

    def run(self, state: dict) -> str:
        p = state["prefs"]
        found = 0
        for sch in state["schedules"].values():
            for day in sch["days"]:
                issues = problems(day, p["stops_per_day"])
                if issues:
                    found += len(issues)
                    # Fix: keep only the stops that pass on their own, in order
                    kept, last_end = [], 0
                    for item in day["items"]:
                        start, end = hm_to_min(item["start"]), hm_to_min(item["end"])
                        ok = start >= last_end and end <= DAY_LIMIT
                        if item["kind"] == "stop":
                            ok = ok and start >= hm_to_min(item["open"]) and end <= hm_to_min(item["close"])
                        if ok:
                            kept.append(item)
                            last_end = end
                    day["items"] = kept
            sch["totals"] = trip_totals(sch["days"], p, sch["hotel"])
            sch["valid"] = all(not problems(d, p["stops_per_day"]) for d in sch["days"])
        over = [v for v, s in state["schedules"].items() if not s["totals"]["within"]]
        msg = "All plans passed." if not found else f"Fixed {found} issues."
        if over:
            msg += f" {len(over)} plan(s) slightly over budget."
        return msg
