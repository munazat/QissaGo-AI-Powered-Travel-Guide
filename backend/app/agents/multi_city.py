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
    back = (route[-1], home) if home and home != route[-1] else None
    return into, back


def hop_info(a: str, b: str, cat: Catalog, prefs: TripPreferences) -> dict:
    """One-way road trip between two cities (half of the return-trip rule in costs.py)."""
    size = prefs.size()
    rate = cat.cities[b]["transport_per_km"]
    cost = costs.travel_to_city(a, b, size, prefs.travel_mode, rate) // 2
    km = distances.road_km(a, b) or 0
    hours = distances.road_hours(a, b) or 0
    return {
        "from": cat.cities[a]["name"],
        "to": cat.cities[b]["name"],
        "km": round(km),
        "minutes": round(hours * 60),
        "cost": int(round(cost, -2)),
    }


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
    infos = [h for h in arrive if h] + ([hop_info(*back, cat, prefs)] if back else [])
    travel = sum(h["cost"] for h in infos)
    total_days = sum(c.days for c in legs)
    flags = prefs.model_dump()
    pays_travel, pays_stay = counts_travel(flags), counts_stay(flags)
    city_budget = max(0, prefs.budget - (travel if pays_travel else 0))

    results, start, look = [], prefs.start_date, Lookup()
    for c in legs:
        leg_prefs = prefs.model_copy(
            update={
                "city": c.city,
                "days": c.days,
                "start_date": start,
                "budget": city_budget * c.days // total_days,
                "home_city": None,
                "multi": [],
                "stay_name": None,
                "stay_lat": None,
                "stay_lon": None,
            }
        )
        r = Orchestrator().run(leg_prefs, cat)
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
                    day["items"] = [item, *d["items"]]
                    if i == 0:
                        _ground_departure(day, item, departure)
                days.append(day)
            rows = [{**row, "day": row["day"] + len(per_day)} for row in t["per_day"]]
            if i < len(results) - 1 and "no_stay" not in prefs.needs and pays_stay:
                # the night after moving on is spent in the next city
                night = costs.hotel_rate(cat.cities[results[i + 1][0].city], t["hotel"]) * costs.rooms(prefs.size())
                rows[-1]["stay"] += night
                rows[-1]["total"] += night
                extra_nights += night
            per_day += rows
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


def add_journey(plans: list[dict], prefs: TripPreferences, cat: Catalog) -> None:
    """Single-city trip from another city: show the road trip there on day 1 and home on the last day.
    The cost is already in totals["travel_to_city"], so these items only show distance and time."""
    home, city = prefs.home_city, prefs.city
    if not home or home == city or home not in cat.cities or distances.road_km(home, city) is None:
        return
    if prefs.include_travel is False:
        return
    departure = start_point(prefs.model_copy(update={"city": home}), cat)
    there, back = hop_info(home, city, cat, prefs), hop_info(city, home, cat, prefs)
    for p in plans:
        days = p["plan"]["days"]
        if not days:
            continue
        out = travel_item(there)
        out["start"], out["end"] = min_to_hm(DEPART), min_to_hm(DEPART + there["minutes"])
        home_trip = {**travel_item(back), "journey_return": True}
        ends = [hm_to_min(i["end"]) for i in days[-1]["items"] if i.get("end")]
        leave = max(ends) if ends else (hm_to_min(out["end"]) if len(days) == 1 else DEPART)
        home_trip["start"], home_trip["end"] = min_to_hm(leave), min_to_hm(leave + back["minutes"])
        days[0]["items"] = [out, *days[0]["items"]]
        _ground_departure(days[0], out, departure)
        days[-1]["items"] = [*days[-1]["items"], home_trip]
        p["plan"]["route"] = [there, back]
