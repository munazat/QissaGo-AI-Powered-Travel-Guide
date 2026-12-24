from __future__ import annotations

import copy
import datetime as dt
import itertools
import re
import unicodedata
from difflib import SequenceMatcher

from app.agents.base import hm_to_min, min_to_hm
from app.agents.costs import cars, local_rate
from app.agents.scheduling import DAY_LIMIT, add_ends, layout_day, order_day
from app.services.catalog import Catalog
from app.services.geo import directions_link, google_maps_link, haversine_km, osm_link
from app.services.plan_extras import add_dinner, lunch_from_free_time
from app.services.plan_text import directions

from . import adjust
from .contracts import (
    ChangeKind,
    ChangeRequest,
    ReplanChoice,
    ReplanClarification,
    ReplanDiff,
    StopLookupError,
    TripSettings,
)
from .trip_updates import PREFERENCES_KEY, operational_prefs, revise_trip

REROUTE_KM = 100  # how far from the day's city a route can still start


def apply_change(
    plan: dict, prefs: dict, change: ChangeRequest, catalog: Catalog, execution: dict | None = None
) -> tuple[dict, ReplanDiff]:
    if change.kind == ChangeKind.TRIP_SETTINGS and change.trip is not None:
        return revise_trip(plan, prefs, change.trip, catalog)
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
    skipped: list[str] = []
    moved: list[str] = []
    budget_amount: int | None = None
    context: dict[str, str | int | float | bool] = {}
    message = ""
    if change.context and change.kind != ChangeKind.UPDATE_COSTS:
        context = change.context
        execution.setdefault("context", {}).update(context)

    if change.kind == ChangeKind.POSTPONE:
        updated["execution"] = execution
        message, affected = adjust.postpone(updated, prefs, change)
    elif change.kind == ChangeKind.SWAP_DAYS:
        updated["execution"] = execution
        affected = adjust.swap_days(updated, prefs, change.day, change.target_day, catalog)
        message = f"Day {change.day} and Day {change.target_day} are swapped."
    elif change.kind in (ChangeKind.REPLACE, ChangeKind.EXCLUDE):
        updated["execution"] = execution
        if change.kind == ChangeKind.REPLACE:
            added, removed, affected = adjust.replace(updated, prefs, change, catalog)
        else:
            added, removed, affected = adjust.exclude_kind(updated, prefs, change.query, catalog)
            message = (
                f"{change.query.title()} places are left out."
                if removed
                else f"Your plan has no upcoming {change.query} places; they will stay out of later changes."
            )
    elif change.kind == ChangeKind.STAY:
        updated["execution"] = execution
        place = change.location
        affected = adjust.set_stay(updated, prefs, change.name, place.lat, place.lon, catalog)
        message = f"Your days now start from {change.name}."
    elif change.kind == ChangeKind.UPDATE_COSTS:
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
        day = days[day_index]
        delay = -change.minutes if change.earlier else change.minutes
        if change.start_time is not None:
            first = next((item for item in day["items"] if item.get("start")), None)
            if first is None:
                raise ValueError("This day has no scheduled start time.")
            if any(item.get("id") in completed for item in day["items"]):
                raise ValueError("This day has recorded progress. Delay the upcoming items by a duration instead.")
            delay = hm_to_min(change.start_time) - hm_to_min(first["start"])
        if delay:
            removed.extend(_delay_day(day, delay, completed, prefs, catalog, execution))
            if removed:
                message = f"There is no longer time for {', '.join(removed)}."
            first = next((item for item in day["items"] if item.get("start") and item["kind"] != "travel"), None)
            if first:
                day["start_time_override"] = first["start"]
        affected.add(change.day or 1)
    elif change.kind == ChangeKind.ROUTE_LOCATION:
        location = change.location
        number = change.day
        execution.update(
            day=number,
            current_lat=location.lat,
            current_lon=location.lon,
            uses_live_location=True,
        )
        updated["execution"] = execution
        reroute_from_current_location(updated, number, prefs, catalog)
        message = f"Day {number} starts from the location you shared."
        affected.add(number)
    elif change.kind == ChangeKind.VISIT_DURATION:
        source, stop = _find_stop(days, change, completed)
        if stop is None:
            raise StopLookupError(_not_in_plan(change.place_id))
        if stop["id"] in completed:
            raise ValueError("The duration of a recorded visit cannot change.")
        stop["minutes"] = change.visit_minutes
        affected.add(source + 1)
        message = f"Allow {change.visit_minutes} minutes at {stop['name']}."
    elif change.kind == ChangeKind.DAY_ENDPOINT:
        number = change.day or (1 if change.endpoint == "start" else len(days))
        day = days[_index(number, days)]
        city_id = city_for_day(prefs, number)
        if change.endpoint == "start" and any(item.get("id") in completed for item in day["items"]):
            raise ValueError("This day has recorded visits. Share your current location to reroute its upcoming stops.")
        available = catalog.pois(city_id)
        place = _find_poi(available, change.place_id or "", [])
        if place is None:
            raise StopLookupError(f"I couldn't match {change.place_id} to a known place in this day's city.")
        day[f"{change.endpoint}_override"] = {key: place[key] for key in ("name", "lat", "lon")}
        if change.endpoint == "start":
            day.pop("linked_origin", None)
            if execution.get("day") == number:
                for key in ("current_lat", "current_lon"):
                    execution.pop(key, None)
                updated["execution"] = execution
        message = f"Day {number} {'starts' if change.endpoint == 'start' else 'ends'} at {place['name']}."
        affected.add(number)
    elif change.kind in (ChangeKind.MARK_VISITED, ChangeKind.MARK_SKIPPED):
        source_index, item = _find_stop(days, change)
        if item is None:
            raise StopLookupError(_not_in_plan(change.place_id))
        visiting = change.kind == ChangeKind.MARK_VISITED
        state = "completed_stop_ids" if visiting else "skipped_stop_ids"
        other = "skipped_stop_ids" if visiting else "completed_stop_ids"
        execution[state] = sorted(set(execution.get(state, [])) | {item["id"]})
        if other in execution:
            execution[other] = [stop for stop in execution[other] if stop != item["id"]]
        affected.add(source_index + 1)
        (visited if visiting else skipped).append(item["name"])
    elif change.kind == ChangeKind.SHORTEN_TRIP:
        keep = change.days_to_keep if change.days_to_keep is not None else len(days) - 1
        index = _index(change.day, days) if change.day is not None else keep
        middle = index < keep
        if middle and len(prefs.get("multi") or []) > 1:
            raise ValueError(
                "Removing this day would change the city transfers. You can remove the final day or clear this day's upcoming stops."
            )
        if not 1 <= keep < len(days):
            raise ValueError(f"Choose a shorter trip with at least one day. This trip has {len(days)} day(s).")
        earlier_legs = sum(leg["days"] for leg in (prefs.get("multi") or [])[:-1])
        if keep <= earlier_legs:
            raise ValueError("Keep at least one day in the final city when shortening a multi-city trip.")
        if any(item["id"] in completed for day in days[index:] for item in day["items"] if item["kind"] == "stop"):
            raise ValueError("A day with recorded progress cannot be removed or moved to another date.")
        if middle:
            removed_days = [days[index]["day"]]
            date = dt.date.fromisoformat(days[index]["date"])
            inbound = [
                item for item in days[index]["items"] if item["kind"] == "travel" and not item.get("journey_return")
            ]
            origin = days[index].get("journey_origin")
            del days[index]
            for offset, day in enumerate(days[index:]):
                new_date = date + dt.timedelta(days=offset)
                day.update(day=index + offset + 1, date=new_date.isoformat(), weekday=new_date.strftime("%a"))
            if inbound:
                days[index]["items"] = inbound + days[index]["items"]
            if origin:
                days[index]["journey_origin"] = origin
        else:
            removed_days = [day["day"] for day in days[keep:]]
            del days[keep:]
        if (execution.get("day") or 0) > index:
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
        adjust.remember_removed(updated, [item["id"] for item in upcoming])
        day["items"] = [item for item in day["items"] if item not in upcoming]
        affected.add(day_index + 1)
    elif change.kind in (ChangeKind.REMOVE, ChangeKind.MOVE, ChangeKind.CHANGE_DAY):
        source_index, item = _find_stop(days, change, completed)
        if item is None:
            raise StopLookupError(_not_in_plan(change.place_id))
        if item.get("id") in completed:
            raise ValueError("That stop is already completed and cannot be changed.")
        days[source_index]["items"].remove(item)
        affected.add(source_index + 1)
        if change.kind == ChangeKind.REMOVE:
            adjust.remember_removed(updated, [item["id"]])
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
        query = (change.place_id or "").casefold()
        if query in {"any", "another place", "one more place", "another stop", "one more stop"}:
            existing = {
                item.get("id")
                for scheduled_day in days
                for item in scheduled_day.get("items", [])
                if item.get("kind") == "stop"
            }
            candidates = sorted(
                (candidate for candidate in catalog.pois(city_id) if candidate.get("id") not in existing),
                key=lambda candidate: (
                    -candidate.get("priority", 0),
                    candidate.get("cost_pp", 0),
                    candidate["name"],
                ),
            )
            poi = None
            for candidate in candidates:
                trial_day = copy.deepcopy(days[target_index])
                trial_stop = copy.deepcopy(candidate)
                trial_stop["kind"] = "stop"
                trial_stop.setdefault("score", trial_stop.get("priority", 0))
                trial_day["items"].append(trial_stop)
                try:
                    _reschedule(trial_day, prefs, catalog, execution)
                except ValueError:
                    continue
                poi = candidate
                break
            if poi is None:
                raise ValueError(
                    f"Day {target_index + 1} has no unused catalogue place that fits its remaining time. "
                    "Choose another day, remove a stop, or name a specific place."
                )
        else:
            poi = _find_poi(catalog.pois(city_id), change.place_id or "", days)
        if poi is None:
            raise StopLookupError(f"Place '{change.place_id}' is not available in this city.")
        if any(item.get("id") == poi["id"] for day in days for item in day.get("items", [])):
            raise ValueError("That place is already in the itinerary.")
        new_item = copy.deepcopy(poi)
        new_item["kind"] = "stop"
        new_item.setdefault("score", new_item.get("priority", 0))
        days[target_index]["items"].append(new_item)
        affected.add(target_index + 1)
        added.append(poi["name"])
        if poi["id"] in updated.get("removed_places", []):
            updated["removed_places"].remove(poi["id"])

    if change.kind not in (
        ChangeKind.START_LATER,
        ChangeKind.MARK_VISITED,
        ChangeKind.MARK_SKIPPED,
        ChangeKind.ROUTE_LOCATION,
        ChangeKind.POSTPONE,
        ChangeKind.SWAP_DAYS,
        ChangeKind.REPLACE,
        ChangeKind.EXCLUDE,
        ChangeKind.STAY,
    ):
        for day_number in sorted(affected):
            _reschedule(
                days[day_number - 1],
                prefs,
                catalog,
                execution,
                keep_order=change.kind in (ChangeKind.REMOVE, ChangeKind.CLEAR_STOPS),
            )

    diff = ReplanDiff(
        affected_days=sorted(affected),
        cleared_days=sorted(affected) if change.kind == ChangeKind.CLEAR_STOPS else [],
        removed_days=removed_days,
        added=added,
        removed=removed,
        visited=visited,
        skipped=skipped,
        moved=moved,
        budget_amount=budget_amount,
        context=context,
        reason=change.kind.value,
        message=message,
    )
    updated["days"] = days
    if (
        change.kind
        in (ChangeKind.MARK_VISITED, ChangeKind.MARK_SKIPPED, ChangeKind.UPDATE_BUDGET, ChangeKind.UPDATE_CONTEXT)
        or context
    ):
        updated["execution"] = execution
    return updated, diff


def apply_changes(
    plan: dict, prefs: dict, changes: list[ChangeRequest], catalog: Catalog, execution: dict | None = None
) -> tuple[dict, ReplanDiff]:
    current = copy.deepcopy(plan)
    combined = ReplanDiff(
        affected_days=[], added=[], removed=[], visited=[], moved=[], budget_amount=None, context={}, reason="multiple"
    )
    settings = copy.deepcopy(prefs)
    changes = merge_settings(changes)
    for index, change in enumerate(changes):
        try:
            if len(changes) == 1 and change.kind == ChangeKind.TRIP_SETTINGS and change.trip is not None:
                current, diff = revise_trip(current, settings, change.trip, catalog, fit_budget=True)
            else:
                current, diff = apply_change(current, settings, change, catalog, current.get("execution", execution))
        except ReplanClarification as exc:
            choices = [
                ReplanChoice(label=choice.label, changes=[*changes[:index], *choice.changes, *changes[index + 1 :]])
                for choice in exc.choices
            ]
            raise ReplanClarification(str(exc), choices) from exc
        combined.affected_days = sorted(set(combined.affected_days) | set(diff.affected_days))
        combined.cleared_days = sorted(set(combined.cleared_days) | set(diff.cleared_days))
        combined.removed_days.extend(diff.removed_days)
        combined.added_days.extend(diff.added_days)
        combined.settings.extend(diff.settings)
        combined.allow_over_budget = combined.allow_over_budget or diff.allow_over_budget
        if diff.trip_budget is not None:
            combined.trip_budget = diff.trip_budget
        if current.get(PREFERENCES_KEY):
            saved = current[PREFERENCES_KEY]
            saved["days"] = len(current["days"])
            if saved.get("multi"):
                tail = saved["multi"][-1]
                tail["days"] = saved["days"] - sum(leg["days"] for leg in saved["multi"][:-1])
            settings = operational_prefs(settings, saved)
        settings.update(current.get("cost_choices", {}))
        combined.added.extend(diff.added)
        combined.removed.extend(diff.removed)
        combined.visited.extend(diff.visited)
        combined.skipped.extend(diff.skipped)
        combined.moved.extend(diff.moved)
        if diff.budget_amount is not None:
            combined.budget_amount = diff.budget_amount
        combined.context.update(diff.context)
        combined.message = combined.message or diff.message
        if current.get("execution"):
            combined_context = current["execution"].get("context", {})
            combined.context.update(combined_context)
    if combined.affected_days or combined.removed_days:
        refreshed = reconnect_days(current, settings, catalog)
        combined.affected_days = sorted(set(combined.affected_days) | refreshed)
    remaining_days = {day["day"] for day in current["days"]}
    combined.affected_days = [day for day in combined.affected_days if day in remaining_days]
    combined.removed_days.sort()
    return current, combined


def merge_settings(changes: list[ChangeRequest]) -> list[ChangeRequest]:
    """Trip-wide settings asked for together are applied together ("5 of us now, budget 80k")."""
    merged: dict = {}
    for change in changes:
        if change.kind == ChangeKind.TRIP_SETTINGS and change.trip is not None:
            values = change.trip.model_dump(exclude_none=True, exclude_defaults=True)
            if merged.keys() & values.keys():
                return changes  # the same setting twice: keep the order given
            merged.update(values)
    if sum(change.kind == ChangeKind.TRIP_SETTINGS for change in changes) < 2:
        return changes
    first = next(i for i, change in enumerate(changes) if change.kind == ChangeKind.TRIP_SETTINGS)
    rest = [change for change in changes if change.kind != ChangeKind.TRIP_SETTINGS]
    try:
        trip = TripSettings(**merged)
    except ValueError:
        return changes
    rest.insert(first, ChangeRequest(kind=ChangeKind.TRIP_SETTINGS, trip=trip))
    return rest


def _delay_day(
    day: dict, minutes: int, completed: set[str], prefs: dict, catalog: Catalog, execution: dict
) -> list[str]:
    """Shift the day's times. When running late leaves no room, lay the day out again without the last stops."""
    trial = copy.deepcopy(day)
    try:
        _shift_day(trial, minutes, completed)
    except ValueError as too_late:
        first = next((i for i in day["items"] if i.get("start") and i["kind"] != "travel"), None)
        if minutes < 0 or first is None:
            raise
        later = min_to_hm(min(hm_to_min(first["start"]) + minutes, DAY_LIMIT - 60))
        ahead = [i for i in day["items"] if i["kind"] == "stop" and i["id"] not in completed]
        if len(ahead) < 2:
            raise  # one place: its own reason (closing time, end of day) says it best
        # keep as many places as still fit, the must-see ones first; drop the rest
        for size in range(len(ahead) - 1, 0, -1):
            subsets = sorted(
                itertools.combinations(ahead, size), key=lambda kept: -sum(i.get("priority", 0) for i in kept)
            )
            for kept in subsets:
                ids = {i["id"] for i in kept}
                trial = {**copy.deepcopy(day), "start_time_override": later}
                trial["items"] = [
                    i for i in trial["items"] if i["kind"] != "stop" or i["id"] in ids or i["id"] in completed
                ]
                try:
                    _reschedule(trial, prefs, catalog, execution)
                except ValueError:
                    continue
                day.clear()
                day.update(trial)
                return [i["name"] for i in ahead if i["id"] not in ids]
        raise ValueError(
            f"Starting at {later} leaves no time for any of this day's places: they close before then. "
            "Clear the day, or choose an earlier time."
        ) from too_late
    day.clear()
    day.update(trial)
    return []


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


def _not_in_plan(name: str | None) -> str:
    return f"I couldn't find '{name}' in your plan. Check the name, or tap the stop on the plan to change it."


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
        if not matches:
            matches = [entry for entry in _similar_places(candidates, query) if entry[1]["id"] not in locked]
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
    plain = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", plain)).removeprefix("the ")


def _match_places(candidates: list[tuple[int, dict]], place_id: str) -> list[tuple[int, dict]]:
    query = _clean_place(place_id)
    if not query:
        return []
    if exact_id := [entry for entry in candidates if entry[1].get("id", "").casefold() == place_id.casefold()]:
        return exact_id
    named = [(entry, _clean_place(entry[1]["name"])) for entry in candidates]
    return [entry for entry, name in named if name == query] or [
        entry for entry, name in named if f" {query} " in f" {name} "
    ]


def _similar_places(candidates: list[tuple[int, dict]], query: str) -> list[tuple[int, dict]]:
    if len(query) < 4:
        return []
    scored = []
    for entry in candidates:
        name = _clean_place(entry[1]["name"])
        score = max(SequenceMatcher(None, query, form).ratio() for form in [name, *name.split()])
        if score >= 0.78:
            scored.append((score, entry))
    best = max((score for score, _ in scored), default=0)
    return [entry for score, entry in scored if best - score < 0.08]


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
    candidates = list(enumerate(pois))
    matches = _match_places(candidates, query) or _similar_places(candidates, cleaned)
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
        if start < 0:
            raise ValueError("That change would put a stop before the start of the day.")
        if end > DAY_LIMIT:
            raise ValueError("That change would push the day past the allowed end time.")
        if start < previous_end:
            raise ValueError("That change would overlap another item on this day.")
        if (
            not locked
            and item["kind"] == "stop"
            and (start < hm_to_min(item["open"]) or end > hm_to_min(item["close"]))
        ):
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
    if haversine_km(origin["lat"], origin["lon"], city["lat"], city["lon"]) > REROUTE_KM:
        raise ValueError(f"To start this day's route from your location, be within {REROUTE_KM} km of {city['name']}.")
    locked = set(execution.get("completed_stop_ids", [])) | set(execution.get("skipped_stop_ids", []))
    if not any(item["kind"] == "stop" and item["id"] not in locked for item in day["items"]):
        raise ValueError("This day has no upcoming stops to route to.")
    _reschedule(day, prefs, catalog, execution)
    day.pop("linked_origin", None)


def reconnect_days(plan: dict, prefs: dict, catalog: Catalog) -> set[int]:
    """Reprice the link when yesterday's planned ending changes, without moving recorded visits."""
    execution = plan.get("execution", {})
    locked = set(execution.get("completed_stop_ids", [])) | set(execution.get("skipped_stop_ids", []))
    days = plan["days"]
    refreshed = set()
    for index, day in enumerate(days[1:], start=1):
        stops = [item for item in day["items"] if item["kind"] == "stop"]
        if not day.get("linked_origin") or not stops or any(item.get("id") in locked for item in stops):
            continue
        if execution.get("day") == day["day"] and _current_location(execution):
            continue
        city = city_for_day(prefs, day["day"])
        end = None
        for previous in reversed(days[:index]):
            if city_for_day(prefs, previous["day"]) != city:
                break
            end = previous.get("end_override") or next(
                (item for item in reversed(previous["items"]) if item["kind"] == "stop"), None
            )
            if end:
                break
        start = next((item for item in day["items"] if item["kind"] == "start"), None)
        if end is None and start:
            day["items"].remove(start)
        elif end and (start is None or (start["lat"], start["lon"]) != (end["lat"], end["lon"])):
            point = {
                "kind": "start",
                "type": "start",
                "lat": end["lat"],
                "lon": end["lon"],
                "title": f"Planned start near {end['name']}",
            }
            if start:
                start.update(point)
            else:
                day["items"].insert(0, point)
        else:
            continue
        _reschedule(day, prefs, catalog, execution, keep_order=True)
        refreshed.add(day["day"])
    return refreshed


def _reschedule(
    day: dict, prefs: dict, catalog: Catalog, execution: dict | None = None, *, keep_order: bool = False
) -> None:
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
    origin = shared or day.get("start_override") or endpoint("start")
    back = day.get("end_override") or endpoint("return")
    if (day.get("start_override") or day.get("end_override")) and not remaining:
        raise ValueError("This day needs an upcoming stop before its route endpoints can be changed.")
    ordered = remaining if keep_order else order_day(remaining, weather, origin)
    day_start = day.get("start_time_override") or prefs.get("day_start", "09:00")
    arrivals = [
        item["end"]
        for item in day["items"]
        if item["kind"] == "travel" and not item.get("journey_return") and item.get("end")
    ]
    if arrivals:
        day_start = max(day_start, max(arrivals))
    end_limit = (day.get("visit_window") or [0, DAY_LIMIT])[1]
    if execution.get("day") == day.get("day") and execution.get("current_time"):
        day_start = max(day_start, execution["current_time"])
    if execution.get("fatigue") == "high":
        day_start = min_to_hm(min(hm_to_min(day_start) + 60, DAY_LIMIT - 60))
    size = prefs.get("group_size") or prefs.get("size") or 1
    vehicles = cars(size)
    rate = local_rate(
        city, prefs.get("travel_mode", "bus"), prefs.get("fuel_type"), prefs.get("include_fuel") is not False
    )
    # Previously unpriced suggested hotel markers should not add travel charges on removal.
    legacy_hotel = origin and origin.get("hotel") and not origin.get("priced")
    priced_origin = None if keep_order and legacy_hotel else origin
    priced_return = None if keep_order and back and not back.get("leg") and not day.get("end_override") else back
    items, dropped = layout_day(
        ordered,
        weather,
        day_start,
        rate,
        vehicles,
        city,
        priced_origin,
        end_limit=end_limit,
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
    travel = [item for item in day["items"] if item["kind"] == "travel" and not item.get("journey_return")]
    return_journey = [item for item in day["items"] if item.get("journey_return")]
    if origin or (remaining and day.get("end_override")):
        start = origin or remaining[0]
        items = add_ends(items, start, priced_return, rate, vehicles, city, day_start)
    if day.get("end_override") and not any(item["kind"] == "return" for item in items):
        raise ValueError("There is not enough time to reach the requested ending point.")
    for item in items:
        source = origin if item["kind"] == "start" else back if item["kind"] == "return" else None
        if source:
            item.update({key: source[key] for key in ("hotel", "place", "priced") if key in source})
    scheduled = {"items": items}
    meals = {
        item["type"]: item
        for item in day["items"]
        if prefs.get("include_food") is not False and item.get("type") in ("lunch", "dinner") and item.get("place")
    }
    if lunch := meals.get("lunch"):
        lunch_from_free_time(scheduled)
        slot = next((item for item in items if item.get("type") == "lunch"), None)
        if slot is not None:
            slot.update({key: lunch[key] for key in ("title", "place", "near", "meal_cost") if key in lunch})
    if dinner := meals.get("dinner"):
        add_dinner(scheduled, dinner["place"], size)
    if return_journey:
        returning = return_journey[0]
        finish = max((hm_to_min(item["end"]) for item in items if item.get("end")), default=hm_to_min(day_start))
        duration = returning["leg"]["minutes"]
        if finish + duration > 23 * 60:
            raise ValueError("This edit leaves too little time for the return journey.")
        returning.update(start=min_to_hm(finish), end=min_to_hm(finish + duration))
    day["items"] = travel + locked + items + return_journey
    points = [(item["lat"], item["lon"]) for item in items if item["kind"] in ("start", "stop", "return")]
    if not shared and day.get("journey_origin") and points:
        points.insert(0, tuple(day["journey_origin"]))
    if day.get("journey_end"):
        points.append(tuple(day["journey_end"]))
    day["route_url"] = directions_link(points)
    day["directions"] = directions({"items": travel + items + return_journey})
    day["km"] = round(sum((item.get("leg") or {}).get("km", 0) for item in items), 1)
    day["travel_minutes"] = sum((item.get("leg") or {}).get("minutes", 0) for item in items)
    day["stops"] = len(locked) + sum(item["kind"] == "stop" for item in items)
    date = dt.date.fromisoformat(day["date"])
    day["weekday"] = date.strftime("%a")


def restore_journey_end(previous: dict, next_plan: dict) -> None:
    last = previous["days"][-1]
    returning = next((item for item in last["items"] if item.get("journey_return")), None)
    route = previous.get("route", [])
    if returning is None and len(route) == 2 and route[0].get("from") == route[1].get("to"):
        item = last["items"][-1] if last["items"] else {}
        if item.get("kind") == "travel" and item.get("title") == f"{route[1]['from']} to {route[1]['to']}":
            returning = item
    if returning:
        day = next_plan["days"][-1]
        if not any(item.get("journey_return") for item in day["items"]):
            day["items"] = [
                item
                for item in day["items"]
                if not (item.get("kind") == "travel" and item.get("title") == returning.get("title"))
            ]
            home = {**returning, "journey_return": True}
            end = max((hm_to_min(item["end"]) for item in day["items"] if item.get("end")), default=9 * 60)
            home.update(start=min_to_hm(end), end=min_to_hm(end + home["leg"]["minutes"]))
            day["items"].append(home)
            if last.get("journey_end"):
                day["journey_end"] = last["journey_end"]
                points = [
                    (item["lat"], item["lon"]) for item in day["items"] if item["kind"] in ("start", "stop", "return")
                ]
                if day.get("journey_origin"):
                    points.insert(0, tuple(day["journey_origin"]))
                day["route_url"] = directions_link([*points, tuple(day["journey_end"])])
            day["directions"] = directions(day)


def _current_location(execution: dict) -> dict | None:
    latitude = execution.get("current_lat")
    longitude = execution.get("current_lon")
    if latitude is None or longitude is None:
        return None
    return {"name": "Your location", "lat": float(latitude), "lon": float(longitude)}
