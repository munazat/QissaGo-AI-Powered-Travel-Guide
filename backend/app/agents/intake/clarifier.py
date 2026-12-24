"""Clarification handler: finds missing or contradictory details and asks ONE clear question,
with quick-reply suggestions the app shows as tappable chips."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from app.agents import costs
from app.agents.budget import HOTEL_LABELS
from app.schemas.preferences import TripPreferences
from app.services.catalog import Catalog

from .details import BEFORE_BUDGET, DETAIL_FIELDS, EARLY, LATE, detail, nearest_cities, next_detail, road_trip


@dataclass
class Question:
    field: str
    text: str
    suggestions: list[str] = field(default_factory=list)


def money(v: int) -> str:
    return f"Rs {v:,}"


def travel_counted(prefs: TripPreferences) -> bool:
    """Same rule as budget.counts_travel, on the chat preferences."""
    if prefs.include_travel is False or prefs.budget_scope == "places_food":
        return False
    return not (prefs.travel_mode == "car" and prefs.include_fuel is False)


def floor(prefs: TripPreferences, cat: Catalog, count_travel: bool | None = None) -> int:
    """Lowest sensible total for the trip, with the same lines as the plan total."""
    counted = travel_counted(prefs) if count_travel is None else count_travel
    if len(prefs.multi) > 1 and not prefs.multi_missing():
        return _multi_floor(prefs, cat, counted)
    home = prefs.home_city if prefs.include_travel is not False else None
    return costs.minimum_trip_cost(
        cat.cities[prefs.city],
        prefs.days,
        prefs.size(),
        "no_stay" in prefs.needs,
        home,
        prefs.travel_mode,
        prefs.budget_scope,
        count_stay=prefs.include_stay is not False,
        count_travel=travel_counted(prefs) if count_travel is None else count_travel,
        fuel_type=prefs.fuel_type or "petrol",
        count_food=prefs.include_food is not False,
    )


def _multi_floor(prefs: TripPreferences, cat: Catalog, counted: bool) -> int:
    """Every city's own minimum, the nights before moving on, and the drives between them."""
    size, fuel, total = prefs.size(), prefs.fuel_type or "petrol", 0
    sleeps = "no_stay" not in prefs.needs and prefs.include_stay is not False and prefs.budget_scope != "places_food"
    for index, c in enumerate(prefs.multi):
        city = cat.cities[c.city]
        total += costs.minimum_trip_cost(
            city,
            c.days,
            size,
            "no_stay" in prefs.needs,
            None,
            prefs.travel_mode,
            prefs.budget_scope,
            count_stay=prefs.include_stay is not False,
            count_travel=counted,
            fuel_type=fuel,
            count_food=prefs.include_food is not False,
        )
        if sleeps and index < len(prefs.multi) - 1:
            total += costs.hotel_rate(city, "budget") * costs.rooms(size)
    if counted:
        route = [c.city for c in prefs.multi]
        stops = [prefs.home_city, *route, prefs.end_city or prefs.home_city]
        total += sum(
            costs.one_way_cost(a, b, size, prefs.travel_mode, fuel)
            for a, b in zip(stops, stops[1:], strict=False)
            if a and b and a != b
        )
    return int(total)


def trip_cost(prefs: TripPreferences, cat: Catalog, mode: str | None = None) -> int:
    """The road trip there and back for the group."""
    return costs.travel_to_city(
        prefs.home_city,
        prefs.city or "",
        prefs.size(),
        mode or prefs.travel_mode,
        prefs.fuel_type or "petrol",
    )


def travel_question(prefs: TripPreferences, cat: Catalog, low: int) -> Question:
    """The trip there is what makes the budget too small (A6a): say so and offer the ways out."""
    home, dest = cat.cities[prefs.home_city]["name"], cat.cities[prefs.city]["name"]
    what = {"car": "Fuel", "taxi": "A taxi"}.get(prefs.travel_mode, "The bus")
    text = (
        f"You are travelling from {home} to {dest}. {what} there and back is about {money(trip_cost(prefs, cat))}, "
        f"so the trip costs at least {money(low)}. Your budget is {money(prefs.budget)}. What should I do?"
    )
    sug = [f"Budget {money(low)}"]
    if prefs.travel_mode != "bus" and trip_cost(prefs, cat, "bus") < trip_cost(prefs, cat):
        sug.append(f"Go by bus (about {money(trip_cost(prefs, cat, 'bus'))})")
    if prefs.travel_mode == "car" and prefs.include_fuel is None:
        sug.append("Leave out the fuel")
    sug.append(f"Only inside {dest}")
    return Question("travel_budget", text, sug)


def ask(field_name: str, prefs: TripPreferences, cat: Catalog) -> Question:
    if field_name == "city":
        names = [c["name"] for c in cat.cities.values()]
        if prefs.current_lat is not None and prefs.current_lon is not None:  # nearest first
            names = [c["name"] for c in nearest_cities(cat, prefs.current_lat, prefs.current_lon)]
        return Question("city", "Which city would you like to visit?", names)
    if field_name == "days":
        return Question("days", "How many days is the trip?", ["1 day", "2 days", "3 days", "4 days", "5 days"])
    if field_name == "start_date":
        return Question("start_date", "When does the trip start?", ["Tomorrow", "This weekend", "Next week"])
    if field_name == "group_type":
        if prefs.group_size and prefs.group_size > 1:
            options = ["Couple", "Family", "Friends"] if prefs.group_size == 2 else ["Family", "Friends"]
            return Question("group_type", f"Who are the {prefs.group_size} of you?", options)
        return Question("group_type", "Who is travelling?", ["Solo", "Couple", "Family", "Friends"])
    if field_name == "group_size":
        return Question("group_size", "How many people in total?", ["3 people", "4 people", "5 people", "6 people"])
    if field_name == "budget":
        sug = []
        if prefs.city in cat.cities and prefs.days:
            low = costs.round_up(floor(prefs, cat))
            sug = [money(low), money(costs.round_up(int(low * 1.6))), money(costs.round_up(low * 3))]
        return Question("budget", "What is your total budget in rupees?", sug)
    if field_name == "interests":
        labels = [i["label"] for i in cat.interests.values()]
        return Question("interests", "What would you like to see? Pick a few, or say anything.", labels + ["Anything"])
    if field_name == "multi_days" and prefs.multi_missing():
        name = cat.cities[prefs.multi_missing()]["name"]
        if prefs.multi_total:
            open_legs = sum(c.days is None for c in prefs.multi)
            most = prefs.multi_total - sum(c.days or 0 for c in prefs.multi) - (open_legs - 1)
            options = [f"{n} {'day' if n == 1 else 'days'}" for n in range(1, min(most, 4) + 1)]
            return Question("multi_days", f"Of the {prefs.multi_total} days, how many in {name}?", options)
        return Question("multi_days", f"How many days in {name}?", ["1 day", "2 days", "3 days"])
    if field_name == "home_city":
        others = [c["name"] for cid, c in cat.cities.items() if cid != prefs.city][:4]
        return Question("home_city", "Which city are you starting from?", others)
    if field_name in DETAIL_FIELDS and prefs.city in cat.cities:
        found = detail(field_name, prefs, cat)
        if found:
            return Question(*found)
    if field_name == "pace":
        return Question("pace", "What pace do you prefer?", ["Relaxed", "Balanced", "Packed"])
    return Question("", "Anything else?", [])


def _places(prefs: TripPreferences, cat: Catalog) -> str:
    return " and ".join(cat.cities[c.city]["name"] for c in prefs.multi) or cat.cities[prefs.city]["name"]


def check_conflicts(prefs: TripPreferences, cat: Catalog, today: dt.date) -> Question | None:
    """Contradictions are fixed before anything else. The bad value is cleared."""
    if prefs.city in cat.cities and not cat.pois(prefs.city):
        name = cat.cities[prefs.city]["name"]
        prefs.city = None
        q = ask("city", prefs, cat)
        q.suggestions = [n for n in q.suggestions if n != name]
        q.text = f"Sorry, I do not have places for {name} yet. " + q.text
        return q
    if prefs.start_date and prefs.start_date < today:
        prefs.start_date = None
        q = ask("start_date", prefs, cat)
        q.text = "That date has already passed. " + q.text
        return q
    expected = {"solo": 1, "couple": 2}.get(prefs.group_type or "")
    if expected and prefs.group_size and prefs.group_size != expected:
        prefs.group_type = None
        q = ask("group_type", prefs, cat)
        q.text = f"You mentioned {prefs.group_size} people. " + q.text
        return q
    group_known = bool(prefs.group_size) or prefs.group_type in ("solo", "couple")
    if prefs.budget is not None and prefs.city in cat.cities and prefs.days and group_known:
        low_total = floor(prefs, cat)
        if prefs.budget < low_total:
            low = costs.round_up(low_total)
            if travel_counted(prefs) and road_trip(prefs) and prefs.budget >= floor(prefs, cat, count_travel=False):
                return travel_question(prefs, cat, low)  # the budget is kept; the user picks a way out
            prefs.budget = None
            return Question(
                "budget",
                f"For {prefs.size()} {'person' if prefs.size() == 1 else 'people'} over {prefs.days} "
                f"{'day' if prefs.days == 1 else 'days'} in {_places(prefs, cat)}, "
                f"the minimum is about {money(low)}. What budget should I use?",
                [money(low), money(costs.round_up(int(low * 1.5))), "Fewer days"],
            )
    return None


def next_question(prefs: TripPreferences, cat: Catalog, today: dt.date) -> Question | None:
    conflict = check_conflicts(prefs, cat, today)
    if conflict:
        return conflict
    missing = prefs.missing()
    if "city" in missing:
        return ask("city", prefs, cat)
    # Order: city, where the trip starts and more cities, days per city, dates and group,
    # hotel and what the budget covers, budget, interests, food.
    found = next_detail(prefs, cat, EARLY)
    if found:
        return Question(*found)
    if prefs.multi and prefs.multi_missing():
        return ask("multi_days", prefs, cat)
    before = [f for f in missing if f != "budget"]
    if before:
        return ask(before[0], prefs, cat)
    found = next_detail(prefs, cat, BEFORE_BUDGET)
    if found:
        return Question(*found)
    if missing:
        return ask(missing[0], prefs, cat)
    if not prefs.interests_answered:
        return ask("interests", prefs, cat)
    found = next_detail(prefs, cat, LATE)
    return Question(*found) if found else None


def summary(prefs: TripPreferences, cat: Catalog) -> str:
    city = cat.cities[prefs.city]["name"]
    if prefs.multi:
        city = " then ".join(f"{cat.cities[c.city]['name']} ({c.days})" for c in prefs.multi)
    n = prefs.size()
    parts = [
        f"{city}, {prefs.days} {'day' if prefs.days == 1 else 'days'} from {prefs.start_date:%a %d %b %Y}",
        f"{n} {'person' if n == 1 else 'people'}",
        money(prefs.budget),
    ]
    if prefs.interests:
        parts.append(", ".join(cat.interests[i]["label"].lower() for i in prefs.interests if i in cat.interests))
    parts.append(f"{prefs.pace} pace")
    if prefs.home_city in cat.cities:
        parts.append(f"from {cat.cities[prefs.home_city]['name']}")
    if "no_stay" not in prefs.needs and (prefs.days or 1) >= 2:
        tier = {"budget": "budget", "mid": "mid-range", "luxury": "luxury"}.get(prefs.hotel_tier or "", "")
        parts.append(f"staying at {prefs.stay_name}" if prefs.stay_name else f"{tier} hotel".strip())
    if prefs.budget_scope == "places_food":
        parts.append("budget for places and food only")
    parts.append({"car": "own car", "taxi": "taxi", "bus": "public transport"}[prefs.travel_mode])
    if prefs.travel_mode == "car" and road_trip(prefs) and prefs.include_travel is not False:
        parts.append(f"{prefs.fuel_type or 'petrol'}")
    if road_trip(prefs) and prefs.include_travel is False:
        parts.append(f"only inside {cat.cities[prefs.city]['name']}, travel not in the total")
    elif road_trip(prefs) and prefs.budget_scope != "places_food":
        what = {"car": "fuel", "taxi": "taxi"}.get(prefs.travel_mode, "bus")
        if travel_counted(prefs):
            parts.append(f"{what} there and back about {money(trip_cost(prefs, cat))} in the total")
            bus = trip_cost(prefs, cat, "bus")
            if (
                prefs.travel_mode != "bus"
                and bus < trip_cost(prefs, cat)
                and (costs.road_trip_km(prefs.home_city, prefs.city) or 0) >= 400
            ):
                parts.append(f"by bus it would be about {money(bus)}")
        else:
            parts.append(f"{what} not in the total")
    if prefs.include_stay is False and "no_stay" not in prefs.needs and (prefs.days or 1) >= 2:
        parts.append("hotels not in the total")
    if prefs.include_food is False:
        parts.append("only places, food not in the total")
    if prefs.include_food is not False and prefs.food_pref and prefs.food_pref != "anything":
        parts.append(f"{prefs.food_pref} food")
    line = "; ".join(parts) + "."
    if (
        prefs.hotel_tier in ("mid", "luxury")
        and prefs.include_stay is not False
        and prefs.budget_scope != "places_food"
        and "no_stay" not in prefs.needs
        and not prefs.multi
    ):
        data = cat.cities[prefs.city]
        fixed = costs.stay(data, prefs.days, n, prefs.hotel_tier)
        if prefs.include_food is not False:
            fixed += costs.meals(data, prefs.days, n)
        if travel_counted(prefs):
            fixed += trip_cost(prefs, cat)
        if fixed > prefs.budget:
            tier = HOTEL_LABELS[prefs.hotel_tier]
            line += (
                f" A {tier} stay and the other included fixed costs are about {money(fixed)}. "
                "I’ll look for options with a lower-priced hotel within your budget."
            )
    return line
