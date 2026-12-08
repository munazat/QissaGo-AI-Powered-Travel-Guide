"""Budget agent: reserves food and hotel money first, then picks the best places that still fit."""

from __future__ import annotations

from . import costs
from .base import Agent
from .destination import VARIANTS

AVG_LEG_KM = 5  # rough travel per stop before the real route is known
HOTEL_TIERS = ("budget", "mid", "luxury")
HOTEL_LABELS = {"budget": "budget", "mid": "mid-range", "luxury": "luxury"}


def counts_stay(p: dict) -> bool:
    """Hotel nights are in the total unless the user left them out."""
    return p.get("include_stay") is not False and p.get("budget_scope") != "places_food"


def counts_travel(p: dict) -> bool:
    """The road trip to the city is in the total unless the user left it (or the fuel) out."""
    if p.get("include_travel") is False or p.get("budget_scope") == "places_food":
        return False
    return not (p.get("travel_mode") == "car" and p.get("include_fuel") is False)


def counts_food(p: dict) -> bool:
    """Food is in the total unless the user asked for places only."""
    return p.get("include_food") is not False


def _travel(prefs: dict) -> int:
    """Cost of the road trip there and back (whether or not it is in the total)."""
    if prefs.get("include_travel") is False:
        return 0
    city = prefs["city"] if isinstance(prefs["city"], dict) else {"transport_per_km": 0}
    if end := prefs.get("end_city"):
        here, size, mode = prefs["city_id"], prefs["size"], prefs.get("travel_mode", "bus")
        rate, fuel = city["transport_per_km"], prefs.get("fuel_type")
        return costs.one_way_cost(prefs.get("home_city"), here, size, mode, rate, fuel) + costs.one_way_cost(
            here, end, size, mode, prefs.get("city_rates", {}).get(end, rate), fuel
        )
    return costs.travel_to_city(
        prefs.get("home_city"),
        prefs["city_id"],
        prefs["size"],
        prefs.get("travel_mode", "bus"),
        city["transport_per_km"],
        prefs.get("fuel_type"),
    )


def fixed_spend(prefs: dict, hotel: str) -> int:
    """Money reserved before any place is picked: food, plus hotel and travel when they are in the total."""
    c, days, size = prefs["city"], prefs["days"], prefs["size"]
    spend = costs.meals(c, days, size) if counts_food(prefs) else 0
    if counts_stay(prefs):
        spend += costs.stay(c, days, size, hotel, "no_stay" in prefs["needs"])
    if counts_travel(prefs):
        spend += _travel(prefs)
    return spend


def leg_rate(prefs: dict) -> int:
    """Cost per km inside the city (own car: fuel only)."""
    if "local_rate" in prefs:
        return prefs["local_rate"]
    return prefs["city"]["transport_per_km"]


def _moving(item: dict) -> bool:
    return item["kind"] in ("stop", "return")


def jeep_days(days_out: list[dict]) -> set[int]:
    """Days (1-based) that visit at least one place only reachable by hired jeep."""
    return {d["day"] for d in days_out if any(s["kind"] == "stop" and costs.needs_jeep(s) for s in d["items"])}


def travel_label(prefs: dict) -> str:
    """Plain label for the road trip line, e.g. "Fuel, Islamabad to Bahawalpur and back (1,244 km)"."""
    if prefs.get("end_city") and prefs.get("include_travel") is not False:
        names = prefs.get("city_names") or {}
        points = [
            names.get(point, point) for point in (prefs.get("home_city"), prefs["city_id"], prefs["end_city"]) if point
        ]
        route = [point for index, point in enumerate(points) if index == 0 or points[index - 1] != point]
        return "Intercity travel, " + " to ".join(route) if len(route) > 1 else ""
    km = (
        costs.road_trip_km(prefs.get("home_city"), prefs["city_id"])
        if prefs.get("include_travel") is not False
        else None
    )
    if not km:
        return ""
    names = prefs.get("city_names") or {}
    home = names.get(prefs["home_city"], str(prefs["home_city"]).title())
    here = names.get(prefs["city_id"], str(prefs["city_id"]).title())
    kind = {"car": "Fuel", "taxi": "Taxi"}.get(prefs.get("travel_mode", "bus"), "Bus")
    return f"{kind}, {home} to {here} and back ({km:,.0f} km)"


BUS_HINT_KM = 200  # one-way distance from which the bus is offered as a cheaper option


def bus_option(prefs: dict) -> int:
    """For long trips by car or taxi: what the bus would cost instead, when it is cheaper (else 0)."""
    km = (
        costs.road_trip_km(prefs.get("home_city"), prefs["city_id"])
        if prefs.get("include_travel") is not False
        else None
    )
    if not km or km / 2 < BUS_HINT_KM or prefs.get("travel_mode", "bus") == "bus":
        return 0
    bus = costs.travel_to_city(prefs["home_city"], prefs["city_id"], prefs["size"], "bus")
    return bus if bus < _travel(prefs) else 0


def fuel_info(prefs: dict) -> dict:
    """Fuel type, price per litre and its checked date, for own-car trips."""
    if prefs.get("travel_mode") != "car":
        return {}
    f = costs.fuel(prefs.get("fuel_type"))
    return {**f, "counted": prefs.get("include_fuel") is not False}


def per_day(days_out: list[dict], prefs: dict, hotel: str, jeep: set[int]) -> list[dict]:
    """Cost of each day: places, local travel, jeep, food and that night's hotel."""
    city, size = prefs["city"], prefs["size"]
    traveller = prefs.get("traveller_type", "local")
    counted = counts_stay(prefs) and "no_stay" not in prefs["needs"]
    night = costs.hotel_rate(city, hotel) * costs.rooms(size) if counted else 0
    out = []
    for d in days_out:
        moving = [s for s in d["items"] if _moving(s)]
        row = {
            "day": d["day"],
            "entries": sum(costs.entry_pp(s, traveller) * size for s in d["items"] if s["kind"] == "stop"),
            "transport": 0 if d["day"] in jeep else sum((s.get("leg") or {}).get("cost", 0) for s in moving),
            "jeep": costs.jeep_cost(city, 1, size) if d["day"] in jeep else 0,
            "meals": costs.meals(city, 1, size) if counts_food(prefs) else 0,
            "stay": night if d["day"] < prefs["days"] else 0,  # no hotel after the last day
        }
        row["total"] = sum(row[k] for k in ("entries", "transport", "jeep", "meals", "stay"))
        out.append(row)
    return out


def trip_totals(days_out: list[dict], prefs: dict, hotel: str) -> dict:
    """Final cost of a scheduled plan. On jeep days the hired jeep replaces the per-km taxi fares."""
    city, size, days = prefs["city"], prefs["size"], prefs["days"]
    traveller = prefs.get("traveller_type", "local")
    jeep = jeep_days(days_out)
    stops = [s for d in days_out for s in d["items"] if s["kind"] == "stop"]
    entries = sum(costs.entry_pp(s, traveller) * size for s in stops)
    transport = sum(
        (s.get("leg") or {}).get("cost", 0) for d in days_out if d["day"] not in jeep for s in d["items"] if _moving(s)
    )
    jeep_hire = costs.jeep_cost(city, len(jeep), size)
    meals = costs.meals(city, days, size)
    food_in = counts_food(prefs)
    stay = costs.stay(city, days, size, hotel, "no_stay" in prefs["needs"])
    travel = _travel(prefs)
    # One set of lines for the total, the budget check and "left over": what the user left out
    # is listed under not_included and is in none of them.
    stay_in, travel_in = counts_stay(prefs), counts_travel(prefs)
    total = entries + transport + jeep_hire + (meals if food_in else 0)
    total += (stay if stay_in else 0) + (travel if travel_in else 0)
    lines = (("meals", meals, food_in), ("stay", stay, stay_in), ("travel_to_city", travel, travel_in))
    not_included = {k: v for k, v, inc in lines if v and not inc}
    return {
        "entries": entries,
        "transport": transport,
        "jeep": jeep_hire,
        "jeep_days": len(jeep),
        "meals": meals,
        "stay": stay,
        "hotel": hotel,
        "travel_to_city": travel,
        "home_city": prefs.get("home_city") or "",
        "travel_mode": prefs.get("travel_mode", "bus"),
        "traveller_type": traveller,
        "budget_scope": prefs.get("budget_scope") or "all",
        "total": total,
        "counted": total,  # kept for older screens: the same as the total
        "not_included": not_included,
        "travel_label": travel_label(prefs),
        "bus_option": bus_option(prefs),
        "fuel": fuel_info(prefs),
        "budget": prefs["budget"],
        "left": prefs["budget"] - total,
        "within": total <= prefs["budget"],
        "per_person": round(total / size),
        "per_day": per_day(days_out, prefs, hotel, jeep),
    }


class BudgetAgent(Agent):
    name = "Budget Agent"
    role = "Keeps every plan inside your budget"

    @staticmethod
    def choose_hotel(prefs: dict, preferred: str) -> str:
        if requested := prefs.get("hotel_tier"):
            if not counts_stay(prefs) or fixed_spend(prefs, requested) <= prefs["budget"]:
                return requested
            lower_tiers = HOTEL_TIERS[: HOTEL_TIERS.index(requested)]
            if preferred == "budget":
                return "budget"
            return next(
                (tier for tier in reversed(lower_tiers) if fixed_spend(prefs, tier) <= prefs["budget"]),
                "budget",
            )
        if "no_stay" in prefs["needs"] or preferred == "budget":
            return "budget"
        return "mid" if fixed_spend(prefs, "mid") <= prefs["budget"] * 0.7 else "budget"

    def select(self, ranked: list[dict], prefs: dict, taken: frozenset, hotel: str) -> tuple[list[dict], int]:
        # Places the earlier options didn't use get a small bonus, so the 3 plans differ.
        ranked = sorted(ranked, key=lambda x: -(x["score"] + (0.10 if x["id"] not in taken else 0)))
        size, days, per_day_stops = prefs["size"], prefs["days"], prefs["stops_per_day"]
        target = min(days * per_day_stops, max(days, int(len(ranked) * 0.75)))
        c = prefs["city"]
        spend = fixed_spend(prefs, hotel)
        traveller = prefs.get("traveller_type", "local")
        jeep_paid = False
        leg_cost = AVG_LEG_KM * leg_rate(prefs) * costs.cars(size)
        chosen, skipped = [], 0
        for poi in ranked:
            if len(chosen) >= target:
                break
            cost = costs.entry_pp(poi, traveller) * size + leg_cost
            if costs.needs_jeep(poi) and not jeep_paid:
                cost += costs.jeep_cost(c, 1, size)  # at least one jeep day
            if spend + cost <= prefs["budget"]:
                chosen.append(poi)
                spend += cost
                jeep_paid = jeep_paid or costs.needs_jeep(poi)
            else:
                skipped += 1
        if len(chosen) < days:  # at least one place a day: add the cheapest
            rest = sorted((x for x in ranked if x not in chosen), key=lambda x: costs.entry_pp(x, traveller))
            chosen += rest[: days - len(chosen)]
        return chosen, skipped

    def run(self, state: dict) -> str:
        p = state["prefs"]
        state["selected"], taken, notes = {}, set(), []
        for v in VARIANTS:
            hotel = self.choose_hotel(p, v["hotel"])
            chosen, skipped = self.select(state["ranked"][v["id"]], p, frozenset(taken), hotel)
            state["selected"][v["id"]] = {"pois": chosen, "hotel": hotel, "skipped": skipped}
            taken |= {c["id"] for c in chosen}
            if skipped:
                notes.append(f"{v['label']}: {skipped} over budget")
        extra = (" " + "; ".join(notes) + ".") if notes else ""
        return f"Food and stay reserved first, places chosen within Rs {p['budget']:,}.{extra}"
