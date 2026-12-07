from __future__ import annotations

import copy
import datetime as dt

from app.agents.base import hm_to_min, min_to_hm
from app.agents.costs import cars
from app.agents.intake.agent import IN_CITY_KM
from app.agents.scheduling import DAY_LIMIT, add_ends, layout_day, order_day
from app.services.catalog import Catalog
from app.services.geo import directions_link, google_maps_link, haversine_km, osm_link
from app.services.plan_extras import add_dinner, lunch_from_free_time
from app.services.plan_text import directions

from .contracts import ChangeKind, ChangeRequest, ReplanChoice, ReplanClarification, ReplanDiff


def apply_change(
    plan: dict, prefs: dict, change: ChangeRequest, catalog: Catalog, execution: dict | None = None
) -> tuple[dict, ReplanDiff]:
    updated = copy.deepcopy(plan)
    days = updated.get("days", [])
    execution = copy.deepcopy(execution or {})
    execution.update(copy.deepcopy(plan.get("execution", {})))
    completed = set(execution.get("completed_stop_ids", [])) | set(execution.get("skipped_stop_ids", []))
    affected: set[int] = set()
    added: list[str] = []
    removed: list[str] = []
    removed_days: list[int] = []
    visited: list[str] = []
    moved: list[str] = []
    budget_amount: int | None = None
    context: dict[str, str | int | float | bool] = {}
    message = ""
    if change.context and change.kind != ChangeKind.UPDATE_COSTS:
        context = change.context
        execution.setdefault("context", {}).update(context)

    if change.kind == ChangeKind.UPDATE_COSTS:
        # only what the total counts changes; the places, times and drive stay as they are
        updated["cost_choices"] = {**updated.get("cost_choices", {}), **change.context}
        message = "Your stops stay the same."
    elif change.kind == ChangeKind.UPDATE_BUDGET:
        budget_amount = change.budget_amount
        execution["remaining_budget"] = budget_amount
    elif change.kind == ChangeKind.UPDATE_CONTEXT:
        day_index = _index(change.day, days) if change.day else None
        target_days = [days[day_index]] if day_index is not None else days
        for target_day in target_days:
            if context.get("weather") == "rainy":
                target_day.setdefault("weather", {}).update({"rainy": True, "rain_pct": 100})
            elif context.get("weather") == "clear":
                target_day.setdefault("weather", {}).update({"rainy": False, "rain_pct": 0})
            affected.add(target_day.get("day", days.index(target_day) + 1))
        if context.get("current_time"):
            execution["current_time"] = context["current_time"]
            if change.day:
                execution["day"] = change.day
        if context.get("time_status") == "late":
            execution["time_status"] = "late"
        if context.get("fatigue") == "high":
            execution["fatigue"] = "high"
    elif change.kind == ChangeKind.START_LATER:
        day_index = _index(change.day or 1, days)
        _shift_day(days[day_index], change.minutes, completed)
        affected.add(change.day or 1)
    elif change.kind == ChangeKind.MARK_VISITED:
        source_index, item = _find_stop(days, change)
        if item is None:
            raise ValueError(f"Stop '{change.place_id}' was not found in this itinerary.")
        completed_ids = set(execution.get("completed_stop_ids", []))
        completed_ids.add(item["id"])
        execution["completed_stop_ids"] = sorted(completed_ids)
        affected.add(source_index + 1)
        visited.append(item["name"])
    elif change.kind == ChangeKind.SHORTEN_TRIP:
        if change.day is not None and change.day != len(days):
            raise ValueError(
                f"Only the last day can be removed individually. Use 'shorten the trip to N days' to keep the first N days, or clear stops on Day {change.day}."
            )
        keep = change.days_to_keep if change.days_to_keep is not None else len(days) - 1
        if not 1 <= keep < len(days):
            raise ValueError(f"Choose a shorter trip with at least one day. This trip has {len(days)} day(s).")
        earlier_legs = sum(leg["days"] for leg in (prefs.get("multi") or [])[:-1])
        if keep <= earlier_legs:
            raise ValueError("Keep at least one day in the final city when shortening a multi-city trip.")
        if any(item["id"] in completed for day in days[keep:] for item in day["items"] if item["kind"] == "stop"):
            raise ValueError("A day with recorded progress cannot be removed.")
        removed_days = [day["day"] for day in days[keep:]]
        del days[keep:]
        if (execution.get("day") or 0) > keep:
            for key in ("day", "current_lat", "current_lon", "current_time"):
                execution.pop(key, None)
            updated["execution"] = execution
    elif change.kind == ChangeKind.CLEAR_STOPS:
        day_index = _index(change.day or 1, days)
        day = days[day_index]
        upcoming = [item for item in day["items"] if item.get("kind") == "stop" and item["id"] not in completed]
        if not upcoming:
            raise ValueError(f"Day {day['day']} has no upcoming stops to clear.")
        removed.extend(item["name"] for item in upcoming)
        day["items"] = [item for item in day["items"] if item not in upcoming]
        affected.add(day_index + 1)
    elif change.kind in (ChangeKind.REMOVE, ChangeKind.MOVE, ChangeKind.CHANGE_DAY):
        source_index, item = _find_stop(days, change, completed)
        if item is None:
            raise ValueError(f"Stop '{change.place_id}' was not found in this itinerary.")
        if item.get("id") in completed:
            raise ValueError("That stop is already completed and cannot be changed.")
        days[source_index]["items"].remove(item)
        affected.add(source_index + 1)
        if change.kind == ChangeKind.REMOVE:
            removed.append(item["name"])
        else:
            target_index = _index(change.target_day or 1, days)
            if city_for_day(prefs, source_index + 1) != city_for_day(prefs, target_index + 1):
                raise ValueError("That stop can only be moved to another day in the same city.")
            days[target_index]["items"].append(item)
            affected.add(target_index + 1)
            moved.append(item["name"])
    elif change.kind == ChangeKind.ADD:
        target_index = _index(change.day or 1, days)
        if context.get("weather") == "rainy":
            days[target_index].setdefault("weather", {}).update({"rainy": True, "rain_pct": 100})
        elif context.get("weather") == "clear":
            days[target_index].setdefault("weather", {}).update({"rainy": False, "rain_pct": 0})
        city_id = city_for_day(prefs, target_index + 1)
        poi = _find_poi(catalog.pois(city_id), change.place_id or "", days)
        if poi is None:
            raise ValueError(f"Place '{change.place_id}' is not available in this city.")
        if any(item.get("id") == poi["id"] for day in days for item in day.get("items", [])):
            raise ValueError("That place is already in the itinerary.")
        new_item = copy.deepcopy(poi)
        new_item["kind"] = "stop"
        new_item.setdefault("score", new_item.get("priority", 0))
        days[target_index]["items"].append(new_item)
        affected.add(target_index + 1)
        added.append(poi["name"])

    if change.kind != ChangeKind.START_LATER:
        for day_number in sorted(affected):
            _reschedule(days[day_number - 1], prefs, catalog, execution)

    diff = ReplanDiff(
        affected_days=sorted(affected),
        cleared_days=sorted(affected) if change.kind == ChangeKind.CLEAR_STOPS else [],
        removed_days=removed_days,
        added=added,
        removed=removed,
        visited=visited,
        moved=moved,
        budget_amount=budget_amount,
        context=context,
        reason=change.kind.value,
        message=message,
    )
    updated["days"] = days
    if change.kind in (ChangeKind.MARK_VISITED, ChangeKind.UPDATE_BUDGET, ChangeKind.UPDATE_CONTEXT) or context:
        updated["execution"] = execution
    return updated, diff


def apply_changes(
    plan: dict, prefs: dict, changes: list[ChangeRequest], catalog: Catalog, execution: dict | None = None
) -> tuple[dict, ReplanDiff]:
    current = copy.deepcopy(plan)
    combined = ReplanDiff(
        affected_days=[], added=[], removed=[], visited=[], moved=[], budget_amount=None, context={}, reason="multiple"
    )
    for index, change in enumerate(changes):
        try:
            current, diff = apply_change(current, prefs, change, catalog, current.get("execution", execution))
        except ReplanClarification as exc:
            choices = [
                ReplanChoice(label=choice.label, changes=[*changes[:index], *choice.changes, *changes[index + 1 :]])
                for choice in exc.choices
            ]
            raise ReplanClarification(str(exc), choices) from exc
        combined.affected_days = sorted(set(combined.affected_days) | set(diff.affected_days))
        combined.cleared_days = sorted(set(combined.cleared_days) | set(diff.cleared_days))
        combined.removed_days.extend(diff.removed_days)
        combined.added.extend(diff.added)
        combined.removed.extend(diff.removed)
        combined.visited.extend(diff.visited)
        combined.moved.extend(diff.moved)
        if diff.budget_amount is not None:
            combined.budget_amount = diff.budget_amount
        combined.context.update(diff.context)
        combined.message = combined.message or diff.message
        if current.get("execution"):
            combined_context = current["execution"].get("context", {})
            combined.context.update(combined_context)
    remaining_days = {day["day"] for day in current["days"]}
    combined.affected_days = [day for day in combined.affected_days if day in remaining_days]
    combined.removed_days.sort()
    return current, combined


def _index(day: int, days: list[dict]) -> int:
    if day < 1 or day > len(days):
        raise ValueError(f"Day {day} is outside this itinerary.")
    return day - 1


def city_for_day(prefs: dict, day: int) -> str:
    for segment in prefs.get("multi") or []:
        if day <= segment["days"]:
            return segment["city"]
        day -= segment["days"]
    return prefs.get("city_id") or prefs["city"]


def _find_stop(days: list[dict], change: ChangeRequest, locked: set[str] | None = None) -> tuple[int, dict | None]:
    indexes = range(len(days)) if change.day is None else [_index(change.day, days)]
    query = _clean_place(change.place_id or "")
    ordinal = {"first": 0, "second": 1, "third": 2}.get(query)
    candidates: list[tuple[int, dict]] = []
    for index in indexes:
        for item in days[index].get("items", []):
            if item.get("kind") != "stop":
                continue
            candidates.append((index, item))
    if ordinal is not None:
        return candidates[ordinal] if ordinal < len(candidates) else (-1, None)
    locked = locked or set()
    if not query:
        matches = [(index, item) for index, item in candidates if item["id"] not in locked]
        if not matches:
            raise ValueError(f"Day {change.day} has no upcoming stops to remove.")
        question = f"Which stop on Day {change.day} should I remove?"
    else:
        matches = _match_places(candidates, change.place_id or "")
        question = f"Which stop did you mean by '{change.place_id}'?"
    if len(matches) > 1:
        choices = [
            ReplanChoice(
                label=f"{item['name']} (Day {days[index]['day']})",
                changes=[change.model_copy(update={"place_id": item["id"], "day": days[index]["day"]})],
            )
            for index, item in matches
            if item["id"] not in locked
        ]
        if not choices:
            raise ValueError("Those stops are already completed or skipped and cannot be changed.")
        raise ReplanClarification(question, choices)
    return matches[0] if matches else (-1, None)


def _clean_place(value: str) -> str:
    return " ".join(value.lower().replace("-", " ").replace("’", "'").split()).removeprefix("the ").strip(".")


def _match_places(candidates: list[tuple[int, dict]], place_id: str) -> list[tuple[int, dict]]:
    query = _clean_place(place_id)
    if not query:
        return []
    if exact_id := [entry for entry in candidates if entry[1].get("id") == place_id]:
        return exact_id
    named = [(entry, _clean_place(entry[1]["name"])) for entry in candidates]
    return [entry for entry, name in named if name == query] or [
        entry for entry, name in named if f" {query} " in f" {name} "
    ]


def _find_poi(pois: list[dict], query: str, days: list[dict]) -> dict | None:
    cleaned = _clean_place(query)
    existing = {item.get("id") for day in days for item in day.get("items", []) if item.get("kind") == "stop"}
    topics = {
        "cultural": {"history", "art", "spiritual"},
        "culture": {"history", "art", "spiritual"},
        "historical": {"history"},
        "history": {"history"},
        "museum": {"history", "art"},
        "indoor": {"history", "art", "spiritual"},
        "nature": {"nature"},
        "food": {"food"},
        "shopping": {"shopping"},
    }
    wanted = topics.get(cleaned, set())
    if wanted:
        return next(
            (
                poi
                for poi in pois
                if poi.get("id") not in existing
                and (not poi.get("outdoor") if cleaned == "indoor" else wanted.intersection(poi.get("tags", [])))
            ),
            None,
        )
    matches = _match_places(list(enumerate(pois)), query)
    if len(matches) > 1:
        names = ", ".join(poi["name"] for _, poi in matches)
        raise ValueError(f"Which place did you mean by '{query}'? {names}.")
    return matches[0][1] if matches else None


def _shift_day(day: dict, minutes: int, completed: set[str]) -> None:
    previous_end = 0
    for item in day.get("items", []):
        if not item.get("start") or not item.get("end"):
            continue
        locked = item.get("id") in completed
        delay = 0 if locked else minutes
        start = hm_to_min(item["start"]) + delay
        end = hm_to_min(item["end"]) + delay
        if end > DAY_LIMIT:
            raise ValueError("That change would push the day past the allowed end time.")
        if start < previous_end:
            raise ValueError("That change would overlap another item on this day.")
        if not locked and item["kind"] == "stop" and end > hm_to_min(item["close"]):
            raise ValueError(f"That change would put {item['name']} outside its opening hours.")
        item["start"], item["end"] = min_to_hm(start), min_to_hm(end)
        previous_end = end


def reroute_from_current_location(plan: dict, day_number: int, prefs: dict, catalog: Catalog) -> None:
    days = plan["days"]
    day = days[_index(day_number, days)]
    execution = plan["execution"]
    origin = _current_location(execution)
    if origin is None:
        raise ValueError("Share your location to update the route.")
    city = catalog.cities[city_for_day(prefs, day_number)]
    if haversine_km(origin["lat"], origin["lon"], city["lat"], city["lon"]) > IN_CITY_KM:
        raise ValueError(f"To start this day's route from your location, be within {IN_CITY_KM} km of {city['name']}.")
    locked = set(execution.get("completed_stop_ids", [])) | set(execution.get("skipped_stop_ids", []))
    if not any(item["kind"] == "stop" and item["id"] not in locked for item in day["items"]):
        raise ValueError("This day has no upcoming stops to route to.")
    _reschedule(day, prefs, catalog, execution)


def _reschedule(day: dict, prefs: dict, catalog: Catalog, execution: dict | None = None) -> None:
    execution = execution or {}
    completed = set(execution.get("completed_stop_ids", [])) | set(execution.get("skipped_stop_ids", []))
    locked = [item for item in day.get("items", []) if item.get("kind") == "stop" and item.get("id") in completed]
    stops = [item for item in day.get("items", []) if item.get("kind") == "stop"]
    for stop in stops:
        stop.setdefault("score", stop.get("priority", 0))
    previous = {item.get("id"): item for item in stops}
    weather = day.get("weather", {})
    city = catalog.cities[city_for_day(prefs, day["day"])]
    remaining = [stop for stop in stops if stop.get("id") not in completed]

    def endpoint(kind: str) -> dict | None:
        item = next((item for item in day["items"] if item["kind"] == kind), None)
        if item is None or item.get("lat") is None or item.get("lon") is None:
            return None
        return {**item, "name": item["title"].removeprefix("Back to ")}

    shared = _current_location(execution) if execution.get("day") == day.get("day") else None
    origin = shared or endpoint("start")
    back = endpoint("return")
    ordered = order_day(remaining, weather, origin)
    day_start = prefs.get("day_start", "09:00")
    if execution.get("day") == day.get("day") and execution.get("current_time"):
        day_start = max(day_start, execution["current_time"])
    if execution.get("fatigue") == "high":
        day_start = min_to_hm(min(hm_to_min(day_start) + 60, DAY_LIMIT - 60))
    size = prefs.get("group_size") or prefs.get("size") or 1
    vehicles = cars(size)
    items, dropped = layout_day(
        ordered,
        weather,
        day_start,
        city["transport_per_km"],
        vehicles,
        city,
        origin,
    )
    if dropped:
        raise ValueError(f"These stops no longer fit the day: {', '.join(dropped)}")
    for item in items:
        if item.get("kind") != "stop":
            continue
        old = previous.get(item.get("id"), {})
        for key in ("cost_group", "weather_note", "image", "image_credit", "image_license", "description", "wiki_url"):
            if key in old:
                item[key] = old[key]
        item["map_url"] = google_maps_link(item["lat"], item["lon"])
        item["osm_url"] = osm_link(item["lat"], item["lon"])
    travel = [item for item in day.get("items", []) if item.get("kind") == "travel"]
    if origin:
        items = add_ends(items, origin, back, city["transport_per_km"], vehicles, city, day_start)
    for item in items:
        source = origin if item["kind"] == "start" else back if item["kind"] == "return" else None
        if source:
            item.update({key: source[key] for key in ("hotel", "place") if key in source})
    scheduled = {"items": items}
    meals = {
        item["type"]: item for item in day["items"] if item.get("type") in ("lunch", "dinner") and item.get("place")
    }
    if lunch := meals.get("lunch"):
        lunch_from_free_time(scheduled)
        slot = next((item for item in items if item.get("type") == "lunch"), None)
        if slot is not None:
            slot.update({key: lunch[key] for key in ("title", "place", "near", "meal_cost") if key in lunch})
    if dinner := meals.get("dinner"):
        add_dinner(scheduled, dinner["place"], size)
    day["items"] = travel + locked + items
    points = [(item["lat"], item["lon"]) for item in items if item["kind"] in ("start", "stop", "return")]
    day["route_url"] = directions_link(points)
    day["directions"] = directions({"items": travel + items})
    day["km"] = round(sum((item.get("leg") or {}).get("km", 0) for item in items), 1)
    day["travel_minutes"] = sum((item.get("leg") or {}).get("minutes", 0) for item in items)
    day["stops"] = len(locked) + sum(item["kind"] == "stop" for item in items)
    date = dt.date.fromisoformat(day["date"])
    day["weekday"] = date.strftime("%a")


def _current_location(execution: dict) -> dict | None:
    latitude = execution.get("current_lat")
    longitude = execution.get("current_lon")
    if latitude is None or longitude is None:
        return None
    return {"name": "Your location", "lat": float(latitude), "lon": float(longitude)}
