"""Edits to the unvisited part of a saved plan. Visited and skipped stops never move."""

from __future__ import annotations

import copy
import datetime as dt
import re

from app.agents.budget import HOTEL_TIERS, counts_stay, trip_totals
from app.agents.costs import entry_pp, local_rate
from app.agents.intake.agent import PACE
from app.services.catalog import Catalog
from app.services.weather import seasonal_day

from .contracts import ChangeRequest


def today() -> dt.date:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).date()


def recorded(plan: dict) -> set[str]:
    progress = plan.get("execution") or {}
    return set(progress.get("completed_stop_ids", [])) | set(progress.get("skipped_stop_ids", []))


def locked_days(plan: dict) -> int:
    """How many leading days are finished or under way, and so stay as they are."""
    done = recorded(plan)
    count = 0
    for index, day in enumerate(plan["days"], start=1):
        if dt.date.fromisoformat(day["date"]) < today() or any(item.get("id") in done for item in day["items"]):
            count = index
    return count


def stops_of(day: dict, plan: dict) -> list[dict]:
    """Stops of a day that are still ahead."""
    done = recorded(plan)
    return [item for item in day["items"] if item["kind"] == "stop" and item["id"] not in done]


def remember_removed(plan: dict, ids) -> None:
    """Places the traveller turned down stay out of any later rebuild."""
    plan["removed_places"] = sorted(set(plan.get("removed_places", [])) | set(ids))


def _reschedule(day: dict, prefs: dict, catalog: Catalog, plan: dict, *, keep_order: bool = False) -> None:
    from .service import _reschedule as reschedule

    reschedule(day, prefs, catalog, plan.get("execution") or {}, keep_order=keep_order)


def _city(prefs: dict, number: int) -> str:
    from .service import city_for_day

    return city_for_day(prefs, number)


def add_fitting(plan: dict, prefs: dict, catalog: Catalog, number: int, wanted=None, avoid=()) -> str | None:
    """Add the best unused place that fits the day. `wanted` narrows the choice. Returns its name."""
    day = plan["days"][number - 1]
    used = {item.get("id") for d in plan["days"] for item in d["items"] if item["kind"] == "stop"}
    used |= set(plan.get("removed_places", [])) | set(avoid)
    pool = [p for p in catalog.pois(_city(prefs, number)) if p["id"] not in used and (wanted is None or wanted(p))]
    for place in sorted(pool, key=lambda p: (-p.get("priority", 0), p.get("cost_pp", 0), p["name"])):
        trial = copy.deepcopy(day)
        stop = {**copy.deepcopy(place), "kind": "stop", "score": place.get("priority", 0)}
        trial["items"].append(stop)
        try:
            _reschedule(trial, prefs, catalog, plan)
        except ValueError:
            continue
        day.clear()
        day.update(trial)
        return place["name"]
    return None


FILLER_WORDS = {
    "something",
    "somewhere",
    "some",
    "a",
    "an",
    "the",
    "another",
    "other",
    "different",
    "else",
    "more",
    "place",
    "places",
    "spot",
    "spots",
    "stop",
    "stops",
    "one",
    "kind",
    "of",
    "type",
    "like",
    "nice",
    "good",
}
KIND_WORDS = {
    "historic": "history",
    "historical": "history",
    "heritage": "history",
    "cultural": "history",
    "culture": "history",
    "religious": "spiritual",
    "spiritual": "spiritual",
    "natural": "nature",
    "scenic": "nature",
    "artsy": "art",
    "arts": "art",
    "adventurous": "adventure",
    "eating": "food",
}
INDOOR_WORDS = {"indoor", "indoors", "inside", "covered", "roofed"}
OUTDOOR_WORDS = {"outdoor", "outdoors", "outside", "open-air"}


def describe(query: str) -> str:
    """The words of a request that name a kind of place: "something indoor" -> "indoor"."""
    words = [w for w in re.findall(r"[a-z-]+", query.lower().replace("open air", "open-air")) if w not in FILLER_WORDS]
    return " ".join(words)


def matches(query: str):
    """A test for places of one kind: an interest ("history"), a category ("mosque", "mall"),
    or a setting ("indoor", "outdoor"), alone or together ("indoor history")."""
    words = describe(query).split()
    indoor = any(w in INDOOR_WORDS for w in words)
    outdoor = any(w in OUTDOOR_WORDS for w in words)
    rest = [w for w in words if w not in INDOOR_WORDS | OUTDOOR_WORDS]
    phrase = " ".join(rest) or query.strip().lower()
    tag = KIND_WORDS.get(phrase, phrase)
    word = tag.removesuffix("es" if tag.endswith(("ches", "ses")) else "s")
    by_kind = bool(rest) or not (indoor or outdoor)

    def test(place: dict) -> bool:
        if indoor and place.get("outdoor", True):
            return False
        if outdoor and not place.get("outdoor", True):
            return False
        if not by_kind:
            return True
        return (
            tag in place.get("tags", [])
            or word in place.get("category", "").lower()
            or word in place.get("name", "").lower()
        )

    return test


def exclude_kind(plan: dict, prefs: dict, query: str, catalog: Catalog) -> tuple[list[str], list[str], set[int]]:
    """Take out every upcoming stop of one kind. A day left empty gets another place."""
    test = matches(query)
    cities = {_city(prefs, d["day"]) for d in plan["days"]}
    kind = [p["id"] for city in cities for p in catalog.pois(city) if test(p)]
    if not kind:
        raise ValueError(f"I don't know of any {query} places on this trip. Name a place or a type like museums.")
    done = recorded(plan)
    remember_removed(plan, [i for i in kind if i not in done])
    added, removed, affected = [], [], set()
    for day in plan["days"][:]:
        gone = [s for s in stops_of(day, plan) if test(s)]
        if not gone:
            continue
        day["items"] = [item for item in day["items"] if item not in gone]
        removed += [s["name"] for s in gone]
        affected.add(day["day"])
        _reschedule(day, prefs, catalog, plan, keep_order=True)
        if not stops_of(day, plan) and (name := add_fitting(plan, prefs, catalog, day["day"])):
            added.append(name)
    return added, removed, affected


def replace(plan: dict, prefs: dict, change: ChangeRequest, catalog: Catalog) -> tuple[list[str], list[str], set[int]]:
    """Swap one stop (or every upcoming stop of a day) for something else."""
    from .service import _find_stop

    done = recorded(plan)
    if change.place_id:
        index, stop = _find_stop(plan["days"], change, done)
        if stop is None:
            raise ValueError(f"I couldn't find {change.place_id} in your plan.")
        if stop["id"] in done:
            raise ValueError("That stop is already completed and cannot be changed.")
        targets = [(index + 1, stop)]
    else:
        if not 1 <= change.day <= len(plan["days"]):
            raise ValueError(f"Day {change.day} is outside this itinerary.")
        targets = [(change.day, s) for s in stops_of(plan["days"][change.day - 1], plan)]
        if not targets:
            raise ValueError(f"Day {change.day} has no upcoming stops to replace.")
    added, removed, affected = [], [], set()
    for number, stop in targets:
        day = plan["days"][number - 1]
        before = copy.deepcopy(day)
        day["items"] = [item for item in day["items"] if item is not stop]
        _reschedule(day, prefs, catalog, plan, keep_order=True)
        tags = set(stop.get("tags", []))
        out = [stop["id"], *(s["id"] for _, s in targets)]
        if change.query:  # a kind was asked for: never slip in something unrelated
            name = add_fitting(plan, prefs, catalog, number, matches(change.query), out)
        else:
            name = add_fitting(
                plan, prefs, catalog, number, lambda p, tags=tags: tags & set(p.get("tags", [])), out
            ) or add_fitting(plan, prefs, catalog, number, None, out)
        if name is None:  # nothing else fits: keep the original rather than leave a hole
            day.clear()
            day.update(before)
            continue
        remember_removed(plan, [stop["id"]])
        added.append(name)
        removed.append(stop["name"])
        affected.add(number)
    if not affected:
        if change.query and describe(change.query):
            raise ValueError(
                f"I couldn't find another {describe(change.query)} place that fits that time. Your plan is unchanged."
            )
        raise ValueError("There is no other place that fits that time. Your plan is unchanged.")
    return added, removed, affected


def postpone(plan: dict, prefs: dict, change: ChangeRequest) -> tuple[str, set[int]]:
    """Move the days that have not happened to later (or earlier) dates."""
    days = plan["days"]
    done = recorded(plan)
    first = locked_days(plan) if done else 0  # with nothing visited the whole trip can move
    if first >= len(days):
        raise ValueError("Every day of this trip is already under way, so there is nothing left to move.")
    start = dt.date.fromisoformat(days[first]["date"])
    if change.new_date:
        shift = (dt.date.fromisoformat(change.new_date) - start).days
    else:
        shift = change.shift_days
    if not shift:
        raise ValueError(f"Day {first + 1} is already on {start:%a %d %b}.")
    target = start + dt.timedelta(days=shift)
    if target < today():
        raise ValueError("The new date is in the past. Choose today or a later date.")
    if first and target <= dt.date.fromisoformat(days[first - 1]["date"]):
        raise ValueError("The remaining days must come after the days you have already done.")
    for day in days[first:]:
        date = dt.date.fromisoformat(day["date"]) + dt.timedelta(days=shift)
        day.update(date=date.isoformat(), weekday=date.strftime("%a"))
        day["weather"] = seasonal_day(_city(prefs, day["day"]), date)
    which = "Your trip" if not first else f"Day {first + 1} onwards"
    end = dt.date.fromisoformat(days[-1]["date"])
    note = f"{which} now runs {target:%a %d %b} to {end:%a %d %b}. Weather shown is the seasonal average."
    return note, {d["day"] for d in days[first:]}


def swap_days(plan: dict, prefs: dict, a: int, b: int, catalog: Catalog) -> set[int]:
    days = plan["days"]
    if a == b or not all(1 <= n <= len(days) for n in (a, b)):
        raise ValueError(f"Choose two different days between 1 and {len(days)}.")
    done = recorded(plan)
    if any(item.get("id") in done for n in (a, b) for item in days[n - 1]["items"]):
        raise ValueError("A day with visited stops cannot be swapped.")
    if _city(prefs, a) != _city(prefs, b):
        raise ValueError("Those days are in different cities, so their places cannot be swapped.")
    first, second = stops_of(days[a - 1], plan), stops_of(days[b - 1], plan)
    for number, incoming, outgoing in ((a, second, first), (b, first, second)):
        day = days[number - 1]
        day["items"] = [item for item in day["items"] if item not in outgoing] + incoming
        _reschedule(day, prefs, catalog, plan)
    return {a, b}


def set_stay(plan: dict, prefs: dict, name: str, lat: float, lon: float, catalog: Catalog) -> set[int]:
    """Every upcoming day starts and ends at the place the traveller is staying."""
    affected = set()
    point = {"name": name, "lat": lat, "lon": lon}
    for day in plan["days"][locked_days(plan) :]:
        if not stops_of(day, plan):
            continue
        for end in (True, False):  # without the return when the day has no time for it
            trial = copy.deepcopy(day)
            trial["start_override"] = point
            trial.pop("linked_origin", None)
            if end:
                trial["end_override"] = point
            else:
                trial.pop("end_override", None)
            try:
                _reschedule(trial, prefs, catalog, plan)
            except ValueError:
                continue
            day.clear()
            day.update(trial)
            affected.add(day["day"])
            break
    if not affected:
        raise ValueError("No upcoming day can start from there.")
    return affected


def reprice(plan: dict, prefs: dict, catalog: Catalog) -> set[int]:
    """New group size or way of travelling: same places, new fares and entry totals."""
    affected = set()
    for day in plan["days"][locked_days(plan) :]:
        _reschedule(day, prefs, catalog, plan, keep_order=True)
        for stop in stops_of(day, plan):
            stop["cost_group"] = entry_pp(stop, prefs.get("traveller_type", "local")) * prefs["size"]
        affected.add(day["day"])
    return affected


def set_pace(plan: dict, prefs: dict, catalog: Catalog, lighter: bool) -> tuple[list[str], list[str]]:
    """Fewer stops a day for a relaxed pace, children or older travellers; more for a packed one."""
    limit = PACE[prefs.get("pace") or "balanced"]["stops"]
    if {"elderly", "kids"} & set(prefs.get("needs", [])):
        limit = min(limit, 3)
        lighter = True
    added, removed = [], []
    for day in plan["days"][locked_days(plan) :]:
        stops = stops_of(day, plan)
        if lighter:
            target = min(limit, max(2, len(stops) - 1))
            drop = sorted(reversed(stops), key=lambda s: s.get("priority", 0))[: max(0, len(stops) - target)]
            if drop:
                day["items"] = [item for item in day["items"] if item not in drop]
                removed += [s["name"] for s in drop]
        _reschedule(day, prefs, catalog, plan, keep_order=True)
        if not lighter:
            while len(stops_of(day, plan)) < limit and (name := add_fitting(plan, prefs, catalog, day["day"])):
                added.append(name)
    return added, removed


def priced(plan: dict, prefs: dict, catalog: Catalog, hotel: str) -> dict:
    """Totals of a single-city plan with these preferences."""
    city = catalog.cities[prefs["city_id"]]
    rate = local_rate(
        city, prefs.get("travel_mode", "bus"), prefs.get("fuel_type"), prefs.get("include_fuel") is not False
    )
    p = {**prefs, "city": city, "days": len(plan["days"]), "local_rate": rate, "budget": prefs.get("budget") or 0}
    p["city_names"] = {cid: c["name"] for cid, c in catalog.cities.items()}
    return trip_totals(plan["days"], p, hotel)


def fit_budget(plan: dict, prefs: dict, catalog: Catalog) -> tuple[list[str], list[str], str] | None:
    """Bring the plan under a lower budget: a cheaper hotel first, then drop the costliest low-priority
    upcoming stops, keeping one a day. Returns (removed, notes, hotel), or None if that is not enough."""
    budget = prefs["budget"]
    hotel = plan.get("totals", {}).get("hotel", "budget")
    removed, notes = [], []
    while priced(plan, prefs, catalog, hotel)["total"] > budget and counts_stay(prefs) and hotel != HOTEL_TIERS[0]:
        hotel = HOTEL_TIERS[HOTEL_TIERS.index(hotel) - 1]
        notes.append(f"Hotel changed to {'mid-range' if hotel == 'mid' else hotel} to fit the budget")
    locked = locked_days(plan)
    while priced(plan, prefs, catalog, hotel)["total"] > budget:
        choices = [
            (day, stop) for day in plan["days"][locked:] if len(stops_of(day, plan)) > 1 for stop in stops_of(day, plan)
        ]
        if not choices:
            return None
        day, stop = min(
            choices,
            key=lambda c: (c[1].get("priority", 0), -c[1].get("cost_pp", 0) - (c[1].get("leg") or {}).get("cost", 0)),
        )
        day["items"] = [item for item in day["items"] if item is not stop]
        _reschedule(day, prefs, catalog, plan, keep_order=True)
        removed.append(stop["name"])
    return removed, notes, hotel
