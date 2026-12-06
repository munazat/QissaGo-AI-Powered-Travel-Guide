"""Clarification handler: finds missing or contradictory details and asks ONE clear question,
with quick-reply suggestions the app shows as tappable chips."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from app.agents import costs
from app.schemas.preferences import TripPreferences
from app.services.catalog import Catalog

from .details import BEFORE_BUDGET, DETAIL_FIELDS, EARLY, LATE, detail, nearest_cities, next_detail


@dataclass
class Question:
    field: str
    text: str
    suggestions: list[str] = field(default_factory=list)


def money(v: int) -> str:
    return f"Rs {v:,}"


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
        return Question("group_type", "Who is travelling?", ["Solo", "Couple", "Family", "Friends"])
    if field_name == "group_size":
        return Question("group_size", "How many people in total?", ["3 people", "4 people", "5 people", "6 people"])
    if field_name == "budget":
        sug = []
        if prefs.city in cat.cities and prefs.days:
            low = costs.round_up(
                costs.minimum_trip_cost(
                    cat.cities[prefs.city],
                    prefs.days,
                    prefs.size(),
                    "no_stay" in prefs.needs,
                    prefs.home_city,
                    prefs.travel_mode,
                    prefs.budget_scope,
                )
            )
            sug = [money(low), money(costs.round_up(int(low * 1.6))), money(costs.round_up(low * 3))]
        return Question("budget", "What is your total budget in rupees?", sug)
    if field_name == "interests":
        labels = [i["label"] for i in cat.interests.values()]
        return Question("interests", "What would you like to see? Pick a few, or say anything.", labels + ["Anything"])
    if field_name == "multi_days" and prefs.multi_missing():
        name = cat.cities[prefs.multi_missing()]["name"]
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
    if prefs.budget is not None and prefs.city in cat.cities and prefs.days:
        floor = costs.minimum_trip_cost(
            cat.cities[prefs.city],
            prefs.days,
            prefs.size(),
            "no_stay" in prefs.needs,
            prefs.home_city,
            prefs.travel_mode,
            prefs.budget_scope,
        )
        if prefs.budget < floor:
            low = costs.round_up(floor)
            prefs.budget = None
            return Question(
                "budget",
                f"For {prefs.size()} {'person' if prefs.size() == 1 else 'people'} over {prefs.days} "
                f"{'day' if prefs.days == 1 else 'days'} in {cat.cities[prefs.city]['name']}, "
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
        f"{city}, {prefs.days} {'day' if prefs.days == 1 else 'days'} from {prefs.start_date:%a %d %b}",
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
    if prefs.food_pref and prefs.food_pref != "anything":
        parts.append(f"{prefs.food_pref} food")
    return "; ".join(parts) + "."
