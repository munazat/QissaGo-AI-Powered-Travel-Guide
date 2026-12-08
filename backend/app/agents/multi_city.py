"""Multi-city trips: plans each city with the normal agents, then joins the days
and adds the road travel between cities (distance, time, cost)."""

from __future__ import annotations

import datetime as dt

from app.schemas.preferences import TripPreferences
from app.services import distances
from app.services.catalog import Catalog
from app.services.geo import directions_link
from app.services.plan_extras import Lookup, add_extras

from . import costs
from .base import hm_to_min, min_to_hm
from .budget import counts_food, counts_stay, counts_travel
from .destination import VARIANTS
from .intake.agent import start_point
from .orchestrator import Orchestrator
from .scheduling import DEPART

SUM_KEYS = ("entries", "transport", "jeep", "jeep_days", "meals", "stay")


def hops(prefs: TripPreferences) -> tuple[list[tuple[str, str] | None], tuple[str, str] | None]:
    """Road trip into each city (None for the first city when starting there), and the trip home."""
    route = [c.city for c in prefs.multi]
    home = prefs.home_city
    into: list[tuple[str, str] | None] = [(home, route[0]) if home and home != route[0] else None]
    into += [(a, b) for a, b in zip(route, route[1:], strict=False)]
    end = prefs.end_city or home
    back = (route[-1], end) if end and end != route[-1] else None
    return into, back


def hop_info(a: str, b: str, cat: Catalog, prefs: TripPreferences) -> dict:
    """One-way road trip between two cities (half of the return-trip rule in costs.py)."""
    size = prefs.size()
    cost = costs.one_way_cost(a, b, size, prefs.travel_mode, prefs.fuel_type)
    km = distances.road_km(a, b) or 0
    hours = distances.road_hours(a, b) or 0
    return {
        "from": cat.cities[a]["name"],
        "to": cat.cities[b]["name"],
        "km": round(km),
        "minutes": round(hours * 60),
        "cost": int(round(cost, -2)),
    }


LAST_MINUTE = 23 * 60 + 59
VERY_LONG_DRIVE_MIN = 10 * 60


def clock(minutes: int) -> str:
    """A time on the same day: a drive that runs past midnight is shown up to 23:59."""
    return min_to_hm(min(minutes, LAST_MINUTE))


def drive_notes(route: list[dict]) -> list[str]:
    return [
        f"{h['from']} to {h['to']} is a very long drive (about {h['minutes'] / 60:.0f} hours). "
        "Plan an overnight stop on the way, or add a day."
        for h in route
        if h["minutes"] > VERY_LONG_DRIVE_MIN
    ]


def check_time_for_places(plans: list[dict]) -> None:
    """Refuse a trip that is all driving, with the reason, instead of showing an empty plan."""
    if not plans:
        return
    route = plans[0]["plan"].get("route", [])
    days = len(plans[0]["plan"]["days"])
    nowhere = not any(i["kind"] == "stop" for p in plans for d in p["plan"]["days"] for i in d["items"])
    long = [h for h in route if h["minutes"] > VERY_LONG_DRIVE_MIN]
    if route and (nowhere or (long and len(long) >= days)):
        worst = max(route, key=lambda h: h["minutes"])
        needed = max(4 if long else 2, days + 1)
        raise ValueError(
            f"{worst['from']} to {worst['to']} is about {worst['minutes'] / 60:.0f} hours by road, so a "
            f"{days}-day trip leaves no time to see anything. Please plan at least {needed} days."
        )


def travel_item(h: dict) -> dict:
    leg = {"km": h["km"], "minutes": h["minutes"], "cost": h["cost"]}
    return {
        "kind": "travel",
        "type": "travel",
        "title": f"{h['from']} to {h['to']}",
        "start": "",
        "end": "",
        "leg": leg,
    }


def _ground_departure(day: dict, item: dict, origin: dict | None) -> None:
    if origin is None:
        return
    point = origin["lat"], origin["lon"]
    day["journey_origin"] = list(point)
    item["title"] = f"Your location to {item['title'].split(' to ', 1)[-1]}"
    points = [(stop["lat"], stop["lon"]) for stop in day["items"] if stop["kind"] in ("start", "stop", "return")]
    day["route_url"] = directions_link([point, *points])


def run_multi(prefs: TripPreferences, cat: Catalog, extras: bool = True) -> dict:
    legs = prefs.multi
    into, back = hops(prefs)
    departure = start_point(prefs.model_copy(update={"city": into[0][0]}), cat) if into[0] else None
    arrive = [hop_info(*h, cat, prefs) if h else None for h in into]
    returning = hop_info(*back, cat, prefs) if back else None
    infos = [h for h in arrive if h] + ([returning] if returning else [])
    travel = sum(h["cost"] for h in infos)
    total_days = sum(c.days for c in legs)
    flags = prefs.model_dump()
    pays_travel, pays_stay = counts_travel(flags), counts_stay(flags)
    pays_meals, sleeps = counts_food(flags), pays_stay and "no_stay" not in prefs.needs
    rooms = costs.rooms(prefs.size())

    def nights_cost(tier: str) -> tuple[int, list[int]]:
        """Transfer nights, and each city's food and hotel, for one kind of hotel."""
        moving = sum(costs.hotel_rate(cat.cities[c.city], tier) * rooms for c in legs[:-1]) if sleeps else 0
        per_city = [
            (costs.meals(cat.cities[c.city], c.days, prefs.size()) if pays_meals else 0)
            + (costs.stay(cat.cities[c.city], c.days, prefs.size(), tier) if sleeps else 0)
            for c in legs
        ]
        return moving, per_city

    # set money aside for the kind of hotel the budget can actually pay for
    tiers = ["luxury", "mid", "budget"]
    for tier in tiers[tiers.index(prefs.hotel_tier or "budget") :]:
        transfer_nights, fixed = nights_cost(tier)
        if transfer_nights + sum(fixed) + (travel if pays_travel else 0) <= prefs.budget:
            break
    city_budget = max(0, prefs.budget - (travel if pays_travel else 0) - transfer_nights)
    spare = city_budget - sum(fixed)
    shares = [
        need + spare * c.days // total_days if spare >= 0 else city_budget * need // sum(fixed)
        for c, need in zip(legs, fixed, strict=True)
    ]

    results, start, look = [], prefs.start_date, Lookup()
    for index, c in enumerate(legs):
        leg_prefs = prefs.model_copy(
            update={
                "city": c.city,
                "days": c.days,
                "start_date": start,
                "budget": shares[index],
                "home_city": None,
                "end_city": None,
                "multi": [],
                "stay_name": None,
                "stay_lat": None,
                "stay_lon": None,
            }
        )
        incoming = arrive[index]["minutes"] if arrive[index] else 0
        outgoing = returning["minutes"] if returning and index == len(legs) - 1 else 0
        r = Orchestrator().run(leg_prefs, cat, transfer_minutes=(incoming, outgoing))
        if extras:
            add_extras(r["plans"], r["prefs"], look)
        results.append((c, r))
        start = start + dt.timedelta(days=c.days)

    plans = []
    for variant in [p["variant"] for p in results[0][1]["plans"]]:
        days, per_day, sums, scores, hotels, extra_nights = [], [], dict.fromkeys(SUM_KEYS, 0), [], [], 0
        for i, (c, r) in enumerate(results):
            plan = next(p for p in r["plans"] if p["variant"] == variant)
            t = plan["plan"]["totals"]
            for k in SUM_KEYS:
                sums[k] += t[k]
            scores.append(plan["match_score"])
            hotels += plan["plan"].get("hotels", [])
            hop = arrive[i]  # the road trip into this city
            for j, d in enumerate(plan["plan"]["days"]):
                day = {**d, "day": len(days) + 1, "city": cat.cities[c.city]["name"]}
                if j == 0 and hop:
                    item = travel_item(hop)
                    item.update(start=min_to_hm(DEPART), end=clock(DEPART + hop["minutes"]))
                    day["items"] = [item, *d["items"]]
                    if i == 0:
                        _ground_departure(day, item, departure)
                days.append(day)
            rows = [{**row, "day": row["day"] + len(per_day)} for row in t["per_day"]]
            if i < len(results) - 1 and "no_stay" not in prefs.needs and pays_stay:
                # The transfer leaves on the next morning, so stay in the current city.
                night = costs.hotel_rate(cat.cities[c.city], t["hotel"]) * costs.rooms(prefs.size())
                rows[-1]["stay"] += night
                rows[-1]["total"] += night
                extra_nights += night
            per_day += rows
        if returning:
            _append_return(days[-1], returning, cat.cities[back[1]])
        sums["stay"] += extra_nights
        pays_food = counts_food(prefs.model_dump())
        total = sum(sums[k] for k in ("entries", "transport", "jeep"))
        total += sums["meals"] if pays_food else 0
        total += (sums["stay"] if pays_stay else 0) + (travel if pays_travel else 0)
        left_out = (
            ("meals", sums["meals"], pays_food),
            ("stay", sums["stay"], pays_stay),
            ("travel_to_city", travel, pays_travel),
        )
        not_included = {k: v for k, v, inc in left_out if v and not inc}
        first = next(p for p in results[0][1]["plans"] if p["variant"] == variant)
        totals = {
            **first["plan"]["totals"],
            **sums,
            "travel_to_city": travel,
            "home_city": prefs.home_city or "",
            "total": total,
            "counted": total,
            "not_included": not_included,
            "budget": prefs.budget,
            "left": prefs.budget - total,
            "within": total <= prefs.budget,
            "per_person": round(total / prefs.size()),
            "per_day": per_day,
        }
        stops = [s for d in days for s in d["items"] if s["kind"] == "stop"]
        stats = {
            **first["plan"]["stats"],
            "stops": len(stops),
            "km": round(sum((s.get("leg") or {}).get("km", 0) for s in stops), 1),
        }
        plan = {
            **first["plan"],
            "days": days,
            "totals": totals,
            "stats": stats,
            "hotels": hotels[:5],
            "cities": [cat.cities[c.city]["name"] for c in legs],
            "route": infos,
            "fit_notes": list(dict.fromkeys([*first["plan"].get("fit_notes", []), *drive_notes(infos)])),
        }
        plans.append({**first, "match_score": round(sum(scores) / len(scores)), "plan": plan})

    plans.sort(key=lambda x: -x["match_score"])
    for p in plans:
        p["label"] = next(v["label"] for v in VARIANTS if v["id"] == p["variant"])
    plans[0]["label"] = "Best match"
    trace = [{**t, "message": f"{cat.cities[c.city]['name']}: {t['message']}"} for c, r in results for t in r["trace"]]
    return {
        "prefs": results[0][1]["prefs"],
        "plans": plans,
        "trace": trace,
        "weather_source": results[0][1]["weather_source"],
    }


def _append_return(day: dict, journey: dict, destination: dict) -> None:
    limit = 23 * 60 - journey["minutes"]
    items = day["items"]
    items[:] = [
        item
        for item in items
        if not (item.get("type") in ("lunch", "dinner") and item.get("end") and hm_to_min(item["end"]) > limit)
    ]
    leave = max((hm_to_min(item["end"]) for item in items if item.get("end")), default=DEPART)
    home_trip = {**travel_item(journey), "journey_return": True}
    home_trip.update(start=clock(leave), end=clock(leave + journey["minutes"]))
    items.append(home_trip)
    day["journey_end"] = [destination["lat"], destination["lon"]]
    points = [(item["lat"], item["lon"]) for item in items if item["kind"] in ("start", "stop", "return")]
    if day.get("journey_origin"):
        points.insert(0, tuple(day["journey_origin"]))
    day["route_url"] = directions_link([*points, tuple(day["journey_end"])])


def add_journey(plans: list[dict], prefs: TripPreferences, cat: Catalog) -> None:
    """Attach intercity legs before the first and after the last sightseeing day."""
    if prefs.include_travel is False:
        return
    home, city, end = prefs.home_city, prefs.city, prefs.end_city or prefs.home_city
    there = hop_info(home, city, cat, prefs) if home in cat.cities and distances.road_km(home, city) else None
    back = hop_info(city, end, cat, prefs) if end in cat.cities and distances.road_km(city, end) else None
    if there is None and back is None:
        return
    departure = start_point(prefs.model_copy(update={"city": home}), cat) if there else None
    for candidate in plans:
        days = candidate["plan"]["days"]
        if not days:
            continue
        if there:
            out = travel_item(there)
            out.update(start=min_to_hm(DEPART), end=clock(DEPART + there["minutes"]))
            days[0]["items"] = [out, *days[0]["items"]]
            _ground_departure(days[0], out, departure)
        if back:
            _append_return(days[-1], back, cat.cities[end])
        route = [hop for hop in (there, back) if hop]
        candidate["plan"]["route"] = route
        if notes := drive_notes(route):
            candidate["plan"]["fit_notes"] = [*candidate["plan"].get("fit_notes", []), *notes]
