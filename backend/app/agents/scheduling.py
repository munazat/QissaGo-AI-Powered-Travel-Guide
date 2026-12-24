"""Scheduling agent: splits places into days, orders each day, and sets times with travel,
lunch and opening hours. Outdoor places move away from rain and midday heat."""

from __future__ import annotations

import datetime as dt

from app.services.geo import haversine_km, leg

from . import costs
from .base import Agent, hm_to_min, min_to_hm
from .budget import leg_rate, trip_totals

BUCKET = {"morning": 0, "any": 1, "midday": 2, "evening": 3}
LUNCH_AT, LUNCH_MIN = 12 * 60 + 30, 45
LUNCH_BY = 16 * 60  # later than this it is not lunch any more
LUNCH_EARLIEST = 11 * 60 + 45  # lunch can come this early when a long visit would otherwise skip it
DAY_LIMIT = 21 * 60 + 30
DEPART = 7 * 60  # road trips into the city leave home at 07:00
HOME_BY = 23 * 60  # and the drive home should end by 23:00
LONG_DRIVE_MIN = 6 * 60  # a one-day trip with more driving than this (both ways) gets a warning
OUTING_KM = 50  # a day spread wider than this is one drive out and back, ordered by location


def day_window(p: dict, i: int) -> tuple[int, int]:
    """Minutes from midnight when places can start and must end on day i (0-based).
    With a road trip the first day starts after the drive and the last day ends in time to drive home."""
    start, end = hm_to_min(p["day_start"]), DAY_LIMIT
    drive = p.get("drive_minutes") or 0
    if i == 0:
        start = max(start, DEPART + p.get("arrival_drive_minutes", drive))
    if i == p["days"] - 1:
        end = min(end, HOME_BY - p.get("return_drive_minutes", drive))
    return start, end


def hours_for_places(p: dict) -> float:
    """Hours left for places on a one-day trip with a road trip both ways."""
    start, end = day_window(p, 0)
    return max(0, end - start) / 60


def fit_notes(p: dict, dropped: list[str], over_budget: int) -> list[str]:
    """Plain reasons when fewer places fit than the pace allows (A8)."""
    out = []
    drive = p.get("drive_minutes") or 0
    if drive and p["days"] == 1 and 2 * drive > LONG_DRIVE_MIN:
        out.append(f"Long drive: about {2 * drive / 60:.1f} hours on the road in one day.")
    if dropped:
        names = ", ".join(dropped[:3])
        if drive and p["days"] == 1:
            out.append(
                f"The drive takes about {drive / 60:.1f} hours each way, so only "
                f"{hours_for_places(p):.1f} hours are left for places. Not added: {names}."
            )
        else:
            out.append(f"Not enough time in the day for: {names}.")
    if over_budget:
        word = "place" if over_budget == 1 else "places"
        out.append(f"{over_budget} more {word} would go over your budget.")
    return out


def effective_bucket(poi: dict, day_w: dict) -> str:
    if day_w["hot"] and poi["outdoor"] and poi["best_time"] in ("midday", "any"):
        return "evening"
    return poi["best_time"]


def apart_km(a: dict, b: dict) -> float:
    return haversine_km(a["lat"], a["lon"], b["lat"], b["lon"])


def is_outing(places: list[dict]) -> bool:
    return any(apart_km(a, b) > OUTING_KM for i, a in enumerate(places) for b in places[i + 1 :])


def fit_cost(p: dict, group: list[dict], day_w: dict) -> float:
    """Lower = better fit for this day: close by, not outdoors in rain, different time of day."""
    near = min(haversine_km(p["lat"], p["lon"], g["lat"], g["lon"]) for g in group)
    same = sum(1 for g in group if effective_bucket(g, day_w) == effective_bucket(p, day_w))
    return near + (4 if day_w["rainy"] and p["outdoor"] else 0) + 3 * same


def assign_days(selected: list[dict], days: int, wdays: list[dict]) -> list[list[dict]]:
    n = len(selected)
    base, extra = divmod(n, days)
    counts = [base + (1 if i < extra else 0) for i in range(days)]
    order = sorted(range(days), key=lambda i: -wdays[i]["rain_pct"])  # wettest day chooses first
    pool, result = list(selected), [[] for _ in range(days)]
    for di in order:
        if not counts[di] or not pool:
            continue
        rainy = wdays[di]["rainy"]
        anchor = max(pool, key=lambda p: p["score"] - (0.35 if rainy and p["outdoor"] else 0))
        group = [anchor]
        pool.remove(anchor)
        while len(group) < counts[di] and pool:
            nxt = min(pool, key=lambda p, g=group, w=wdays[di]: fit_cost(p, g, w))
            group.append(nxt)
            pool.remove(nxt)
        result[di] = group
    return result


def sequence_days(groups: list[list[dict]], weather: list[dict], prefs: dict) -> list[list[dict]]:
    """Reduce long jumps between sightseeing areas while keeping weather and travel windows."""
    if len(groups) < 2:
        return groups
    groups = list(groups)

    def centre(group):
        return {key: sum(stop[key] for stop in group) / len(group) for key in ("lat", "lon")}

    route = [centre(group) if group else None for group in groups]
    anchor = prefs.get("start_point") or prefs.get("stay")

    def distance():
        points = [point for point in [anchor, *route] if point]
        return sum(
            haversine_km(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in zip(points, points[1:], strict=False)
        )

    best = distance()
    windows = [day_window(prefs, n) for n in range(len(groups))]
    for i, group in enumerate(groups):
        for j in range(i + 1, len(groups)):
            if not group or len(group) != len(groups[j]) or windows[i] != windows[j]:
                continue
            if any(weather[i][key] != weather[j][key] for key in ("hot", "rainy")):
                continue
            route[i], route[j] = route[j], route[i]
            proposed = distance()
            if proposed + 0.1 < best:
                groups[i], groups[j] = groups[j], groups[i]
                best = proposed
            else:
                route[i], route[j] = route[j], route[i]
    return groups


def order_day(group: list[dict], day_w: dict, origin: dict | None = None) -> list[dict]:
    buckets: dict[int, list[dict]] = {}
    outing = is_outing(group)
    for p in group:
        buckets.setdefault(0 if outing else BUCKET[effective_bucket(p, day_w)], []).append(p)
    ordered, cur = [], origin
    for b in sorted(buckets):
        cands = list(buckets[b])
        while cands:
            nxt = (
                max(cands, key=lambda p: p["score"])
                if cur is None
                else min(cands, key=lambda p: haversine_km(p["lat"], p["lon"], cur["lat"], cur["lon"]))
            )
            cands.remove(nxt)
            ordered.append(nxt)
            cur = nxt
    return ordered


def brk(kind: str, title: str, start: int, end: int) -> dict:
    return {"kind": "break", "type": kind, "title": title, "start": min_to_hm(start), "end": min_to_hm(end)}


def layout_day(
    ordered: list[dict],
    day_w: dict,
    start: str,
    rate: int,
    cars: int,
    city: dict | None = None,
    origin: dict | None = None,
    end_limit: int | None = None,
) -> tuple[list[dict], list[str]]:
    speed = {"speed_kmh": city["speed_kmh"], "road_factor": city["road_factor"]} if city and "speed_kmh" in city else {}
    items: list[dict] = []
    dropped: list[str] = []
    t, prev, lunch_done = hm_to_min(start), origin, False
    outing = is_outing(ordered)
    for poi in ordered:
        travel = leg(prev, poi, rate, cars, **speed) if prev else None
        tmin = travel["minutes"] if travel else 0
        arrive = t + tmin
        opens, closes = hm_to_min(poi["open"]), min(hm_to_min(poi["close"]), end_limit or DAY_LIMIT)
        bucket = effective_bucket(poi, day_w)
        if bucket == "evening" and not outing:
            earliest = 16 * 60 + 30 if day_w["hot"] else 15 * 60
            earliest = max(opens, min(earliest, closes - poi["minutes"]))
            if arrive < earliest:
                gap_start = t
                if items and not lunch_done and t < LUNCH_AT + 60:
                    ls = max(t, LUNCH_AT)
                    items.append(brk("lunch", "Lunch", ls, ls + LUNCH_MIN))
                    lunch_done, gap_start = True, ls + LUNCH_MIN
                if items and earliest - tmin - gap_start >= 60:
                    items.append(brk("rest", "Free time", gap_start, earliest - tmin))
                arrive = earliest
        elif not lunch_done and arrive >= LUNCH_AT and t < LUNCH_BY and items:
            ls = max(t, LUNCH_AT)
            items.append(brk("lunch", "Lunch", ls, ls + LUNCH_MIN))
            lunch_done = True
            arrive = ls + LUNCH_MIN + tmin
        elif not lunch_done and items and t >= LUNCH_EARLIEST and max(arrive, opens) + poi["minutes"] > LUNCH_AT + 60:
            # a long visit would run through lunchtime: eat first
            ls = max(t, 12 * 60)
            items.append(brk("lunch", "Lunch", ls, ls + LUNCH_MIN))
            lunch_done = True
            arrive = ls + LUNCH_MIN + tmin
        arrive = max(arrive, opens)
        end = arrive + poi["minutes"]
        if end > closes:
            dropped.append(poi["name"])
            continue
        items.append(
            {"kind": "stop", **poi, "start": min_to_hm(arrive), "end": min_to_hm(end), "leg": travel, "bucket": bucket}
        )
        t, prev = end, poi
    stops = [i for i in items if i["kind"] == "stop"]
    if not lunch_done and stops and LUNCH_AT <= t < LUNCH_BY and (end_limit is None or t + LUNCH_MIN <= end_limit):
        items.append(brk("lunch", "Lunch", t, t + LUNCH_MIN))  # the day ends around lunchtime
    return items, dropped


def add_ends(
    items: list[dict],
    origin: dict,
    back: dict | None,
    rate: int,
    cars: int,
    city: dict | None,
    start_time: str | None = None,
) -> list[dict]:
    """Adds "start here" before the first stop and, for a hotel, the trip back at the end of the day."""
    stops = [i for i in items if i["kind"] == "stop"]
    if not stops:
        return items
    first = start_time or stops[0]["start"]
    start = {"kind": "start", "type": "start", "title": origin["name"], "lat": origin["lat"], "lon": origin["lon"]}
    out = [{**start, "start": first, "end": first}, *items]
    if back:
        speed = (
            {"speed_kmh": city["speed_kmh"], "road_factor": city["road_factor"]} if city and "speed_kmh" in city else {}
        )
        travel = leg(stops[-1], back, rate, cars, **speed)
        t = hm_to_min(items[-1]["end"])
        if t + travel["minutes"] <= DAY_LIMIT:
            out.append(
                {
                    "kind": "return",
                    "type": "return",
                    "title": f"Back to {back['name']}",
                    "lat": back["lat"],
                    "lon": back["lon"],
                    "start": min_to_hm(t),
                    "end": min_to_hm(t + travel["minutes"]),
                    "leg": travel,
                }
            )
    return out


class SchedulingAgent(Agent):
    name = "Scheduling Agent"
    role = "Orders each day by location, time and weather"

    def build_days(self, chosen: list[dict], p: dict, wdays: list[dict]) -> tuple[list[dict], list[str]]:
        rate, cars = leg_rate(p), costs.cars(p["size"])
        groups = sequence_days(assign_days(chosen, p["days"], wdays), wdays, p)
        days_out, dropped = [], []
        stay = p.get("stay")
        previous = None
        for i, group in enumerate(groups):
            origin = (p.get("start_point") if i == 0 else None) or stay
            city = p["city"]
            far = any(apart_km(city, place) > OUTING_KM for place in group)
            linked = origin is None and bool(group) and (previous is not None or far)
            if linked and previous is not None:
                origin = {
                    "name": f"Planned start near {previous['name']}",
                    "lat": previous["lat"],
                    "lon": previous["lon"],
                }
            elif linked:
                origin = {"name": f"{city['name']} city centre", "lat": city["lat"], "lon": city["lon"]}
            ordered = order_day(group, wdays[i], origin)
            start, end = day_window(p, i)
            items, drop = layout_day(ordered, wdays[i], min_to_hm(start), rate, cars, p["city"], origin, end)
            if drop and is_outing(ordered):  # the far place did not fit: time the rest as an ordinary day
                ordered = order_day([x for x in group if x["name"] not in drop], wdays[i], origin)
                items, more = layout_day(ordered, wdays[i], min_to_hm(start), rate, cars, p["city"], origin, end)
                drop += more
            items = [item for item in items if item["kind"] == "stop" or hm_to_min(item["end"]) <= end]
            if origin:
                if end < DAY_LIMIT:
                    items = add_ends(items, origin, None, rate, cars, p["city"], min_to_hm(start))
                else:
                    items = add_ends(items, origin, stay, rate, cars, p["city"], min_to_hm(start))
            if last := next((item for item in reversed(items) if item["kind"] == "stop"), None):
                previous = last
            dropped += drop
            date = p["start_date"] + dt.timedelta(days=i)
            days_out.append(
                {
                    "day": i + 1,
                    "date": date.isoformat(),
                    "weekday": date.strftime("%a"),
                    "weather": wdays[i],
                    "items": items,
                    "visit_window": [start, end],
                    **({"linked_origin": True} if linked and any(item["kind"] == "start" for item in items) else {}),
                }
            )
        return days_out, dropped

    def run(self, state: dict) -> str:
        p, wdays = state["prefs"], state["weather"]["days"]
        state["schedules"], notes = {}, []
        for vid, sel in state["selected"].items():
            chosen, trimmed = list(sel["pois"]), 0
            for _ in range(8):
                days_out, dropped = self.build_days(chosen, p, wdays)
                totals = trip_totals(days_out, p, sel["hotel"])
                if totals["within"] or len(chosen) <= p["days"]:
                    break
                chosen = sorted(chosen, key=lambda x: x["score"])[1:]  # drop the weakest place
                trimmed += 1
            state["schedules"][vid] = {
                "days": days_out,
                "totals": totals,
                "dropped": dropped,
                "hotel": sel["hotel"],
                "over_budget": sel.get("skipped", 0) + trimmed,
            }
            if trimmed or dropped:
                notes.append(f"{vid}: {trimmed + len(dropped)} removed")
        extra = (" " + "; ".join(notes) + ".") if notes else ""
        return f"Days grouped by area, timed around opening hours, lunch and weather.{extra}"
