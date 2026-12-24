"""Replan trip settings using the same catalogue and pricing as initial generation."""

from __future__ import annotations

import copy
import datetime as dt

from app.agents.multi_city import add_journey, run_multi
from app.agents.orchestrator import Orchestrator, viable_options
from app.schemas.preferences import MAX_DAYS, CityDays, TripPreferences
from app.services import distances
from app.services.catalog import Catalog
from app.services.plan_extras import add_extras

from . import adjust
from .contracts import ReplanDiff, TripSettings

PREFERENCES_KEY = "trip_preferences"


def operational_prefs(previous: dict, updated: dict) -> dict:
    """Add saved settings to the operational metadata needed by stop edits."""
    merged = {**previous, **updated}
    if updated:
        from app.agents.intake.agent import PACE

        merged["city_id"] = merged["city"]
        merged["size"] = TripPreferences(**updated).size()
        merged["day_start"] = (
            "11:00" if "late_start" in merged.get("needs", []) else PACE[merged.get("pace", "balanced")]["start"]
        )
    return merged


def _changes(old: TripPreferences, update: TripSettings, catalog: Catalog) -> tuple[TripPreferences, list[str]]:
    data = old.model_dump()
    notes = []
    routed = bool(update.destination or update.append_city or update.remove_city)
    if routed and (update.days is not None or update.days_delta is not None):
        raise ValueError("Specify the duration for each city when changing the route.")
    if update.days is not None or update.days_delta is not None:
        days = update.days if update.days is not None else old.days + update.days_delta
        if not 1 <= days <= MAX_DAYS:
            raise ValueError(f"The trip must be between 1 and {MAX_DAYS} days.")
        if data["multi"]:
            if days < old.days:
                kept, remaining = [], days
                for leg in data["multi"]:
                    take = min(leg["days"], remaining)
                    if take:
                        kept.append({"city": leg["city"], "days": take})
                    remaining -= take
                if len(kept) < len(data["multi"]):
                    omitted = data["multi"][len(kept) :]
                    notes.append(
                        "Remove later cities: " + ", ".join(catalog.cities[leg["city"]]["name"] for leg in omitted)
                    )
                data["multi"] = kept if len(kept) > 1 else []
            else:
                data["multi"][-1]["days"] += days - old.days
        data["days"] = days
        notes.append(f"Trip length: {days} day(s)")
    if update.group_size is not None or update.group_delta is not None:
        group = update.group_size if update.group_size is not None else old.size() + update.group_delta
        if not 1 <= group <= 30:
            raise ValueError("A trip needs between 1 and 30 travelers.")
        data.update(
            group_size=group,
            group_type={1: "solo", 2: "couple"}.get(group, "family" if old.group_type == "family" else "friends"),
        )
        notes.append(f"Travelers: {group}")
    if update.budget is not None or update.budget_delta is not None:
        amount = update.budget if update.budget is not None else old.budget + update.budget_delta
        if not 0 <= amount <= 100_000_000:
            raise ValueError("The total budget must be a positive amount or zero.")
        data["budget"] = amount
        notes.append(f"Total trip budget: Rs {amount:,}")
    if routed:
        candidate = update.destination or update.append_city or update.remove_city
        if candidate not in catalog.cities:
            raise ValueError("That city is outside the supported catalogue.")
        legs = data["multi"] or [{"city": old.city, "days": old.days}]
        if update.destination:
            legs = [{"city": candidate, "days": old.days}]
        elif update.append_city:
            match = next((leg for leg in legs if leg["city"] == candidate), None)
            if match:
                match["days"] += update.city_days
            else:
                legs.append({"city": candidate, "days": update.city_days})
        elif update.remove_city:
            if not any(leg["city"] == candidate for leg in legs):
                raise ValueError("That city is not in this trip.")
            legs = [leg for leg in legs if leg["city"] != candidate]
            if not legs:
                raise ValueError("The trip needs at least one destination.")
        days = sum(leg["days"] for leg in legs)
        if days > MAX_DAYS:
            raise ValueError(f"The combined route cannot exceed {MAX_DAYS} days.")
        for a, b in zip(legs, legs[1:], strict=False):
            if not distances.road_km(a["city"], b["city"]):
                raise ValueError("The planner has no verified road distance between those cities.")
        data.update(city=legs[0]["city"], days=days, multi=legs if len(legs) > 1 else [])
        if data["city"] != old.city:
            data.update(stay_name=None, stay_lat=None, stay_lon=None)
        notes.append(
            "Destinations: " + ", ".join(f"{catalog.cities[leg['city']]['name']} ({leg['days']} days)" for leg in legs)
        )
    if update.departure_city is not None or update.arrival_city is not None:
        start = update.departure_city or data.get("home_city")
        end = update.arrival_city or data.get("end_city")
        first = data["city"]
        last = data["multi"][-1]["city"] if data["multi"] else first
        for a, b in ((start, first), (last, end)):
            if (
                a is not None
                and b is not None
                and (a not in catalog.cities or b not in catalog.cities or (a != b and not distances.road_km(a, b)))
            ):
                raise ValueError("The catalogue has no road route for the requested trip endpoint.")
        data.update(home_city=start, end_city=end, include_travel=True)
        if update.departure_city:
            notes.append(f"Depart from: {catalog.cities[start]['name']}")
        if update.arrival_city:
            notes.append(f"Finish in: {catalog.cities[end]['name']}")
    if update.food_pref is not None:
        data["food_pref"] = update.food_pref.strip().lower()
        notes.append(f"Food preference: {data['food_pref']}")
        if data.get("include_food") is False and update.include_food is not True:
            notes.append("Food suggestions are off for this trip.")
    if update.include_food is not None:
        data["include_food"] = update.include_food
        notes.append("Include meals in the plan" if update.include_food else "Exclude meals from the plan and budget")
    if update.interests is not None:
        if unknown := set(update.interests) - set(catalog.interests):
            raise ValueError(f"Unknown sightseeing preferences: {', '.join(sorted(unknown))}.")
        data["interests"] = list(dict.fromkeys(update.interests))
        data["interests_answered"] = True
        data["exclusions"] = [interest for interest in data["exclusions"] if interest not in data["interests"]]
        if data["interests"]:
            notes.append(
                "Sightseeing interests: " + ", ".join(catalog.interests[i]["label"] for i in data["interests"])
            )
        else:
            notes.append("Sightseeing interests: flexible")
    if update.travel_mode is not None:
        data.update(travel_mode=update.travel_mode, travel_mode_answered=True)
        notes.append("Travel by " + {"bus": "public transport", "car": "own car", "taxi": "taxi"}[update.travel_mode])
    if update.hotel_tier is not None:
        data["hotel_tier"] = update.hotel_tier
        data["needs"] = [need for need in data["needs"] if need != "no_stay"]
        notes.append(f"Hotel: {'mid-range' if update.hotel_tier == 'mid' else update.hotel_tier}")
    if update.no_stay is not None:
        needs = set(data["needs"]) - {"no_stay"}
        data["needs"] = sorted(needs | ({"no_stay"} if update.no_stay else set()))
        notes.append("No hotel needed" if update.no_stay else "Hotel nights are included")
    if update.pace is not None:
        data["pace"] = update.pace
        notes.append(f"Pace: {update.pace}")
    if update.needs:
        data["needs"] = sorted(set(data["needs"]) | set(update.needs))
        words = {
            "kids": "children",
            "elderly": "older travellers",
            "indoor": "indoor places",
            "late_start": "late starts",
        }
        notes.append("Plan for " + ", ".join(words[need] for need in update.needs))
    return TripPreferences.model_validate(data), notes


def _stop_map(plan: dict) -> dict[str, str]:
    return {item["id"]: item["name"] for day in plan["days"] for item in day["items"] if item["kind"] == "stop"}


def _already_started(plan: dict) -> bool:
    progress = plan.get("execution") or {}
    return (
        bool(progress.get("completed_stop_ids") or progress.get("skipped_stop_ids"))
        or dt.date.fromisoformat(plan["days"][0]["date"]) < dt.date.today()
    )


def _append_same_city(updated: dict, old: TripPreferences, revised: TripPreferences, catalog: Catalog) -> None:
    previous_ids = _stop_map(updated)
    previous = next(
        (item for day in reversed(updated["days"]) for item in reversed(day["items"]) if item["kind"] == "stop"), None
    )
    segment = revised.model_copy(
        update={
            "days": revised.days - old.days,
            "start_date": revised.start_date + dt.timedelta(days=old.days),
            "home_city": None,
            "end_city": None,
            "multi": [],
            "current_lat": previous["lat"] if previous and revised.stay_lat is None else None,
            "current_lon": previous["lon"] if previous and revised.stay_lon is None else None,
            "excluded_places": sorted(set(revised.excluded_places) | previous_ids.keys()),
        }
    )
    result = Orchestrator().run(segment, catalog)
    original = updated["days"]
    options = [
        candidate
        for candidate in result["plans"]
        if all(any(i["kind"] == "stop" for i in d["items"]) for d in candidate["plan"]["days"])
    ]
    if not options:
        raise ValueError("There are not enough unvisited catalogue stops that fit the extra days.")
    days = copy.deepcopy(options[0]["plan"]["days"])
    first = next((item for item in days[0]["items"] if item["kind"] == "start"), None)
    if previous and first and first["title"] == "Your location":
        first["title"] = f"Planned start near {previous['name']}"
        days[0]["linked_origin"] = True
    for day in days:
        day["day"] += old.days
    returning = next((item for item in original[-1]["items"] if item.get("journey_return")), None)
    if returning:
        from app.agents.base import hm_to_min, min_to_hm

        original[-1]["items"].remove(returning)
        endpoint = original[-1].pop("journey_end", None)
        finish = max((hm_to_min(item["end"]) for item in days[-1]["items"] if item.get("end")), default=540)
        end = finish + returning["leg"]["minutes"]
        if end > 23 * 60:
            raise ValueError("The last day leaves too little time for the return journey.")
        days[-1]["items"].append({**returning, "start": min_to_hm(finish), "end": min_to_hm(end)})
        if endpoint:
            from app.services.geo import directions_link

            points = [
                (item["lat"], item["lon"]) for item in days[-1]["items"] if item["kind"] in ("start", "stop", "return")
            ]
            days[-1]["journey_end"] = endpoint
            days[-1]["route_url"] = directions_link([*points, tuple(endpoint)])
    updated["days"] = [*original, *days]


def _lowest_total(plan: dict, prefs: dict, catalog: Catalog) -> int:
    """What a plan already cut down to one place a day costs at the cheapest hotel, rounded up to Rs 500."""
    hotel = adjust.HOTEL_TIERS[0] if adjust.counts_stay(prefs) else plan.get("totals", {}).get("hotel", "budget")
    total = adjust.priced(plan, prefs, catalog, hotel)["total"]
    return -(-total // 500) * 500


def _new_plan(plan: dict, revised: TripPreferences, catalog: Catalog) -> dict:
    if revised.multi:
        result = run_multi(revised, catalog)
    else:
        result = Orchestrator().run(revised, catalog)
        add_journey(result["plans"], revised, catalog)
    proposed = viable_options(result["plans"], revised.budget)[0]
    selected = proposed["plan"]
    if not _stop_map(selected):
        raise ValueError("The trip settings leave no time or budget for sightseeing.")
    if not revised.multi:
        add_extras([proposed], result["prefs"])
    return {**selected, "label": plan.get("label", "Best match"), "image": proposed["image"]}


def _refresh_food(
    plan: dict, revised: TripPreferences, catalog: Catalog, day_cities: list[str], locked_days: set[int]
) -> None:
    for day, city in zip(plan["days"], day_cities, strict=True):
        if day["day"] in locked_days:
            continue
        day["items"] = [item for item in day["items"] if item.get("type") != "dinner"]
        for item in day["items"]:
            if item.get("type") == "lunch":
                item["title"] = "Lunch"
                for key in ("place", "near", "meal_cost"):
                    item.pop(key, None)
        if revised.include_food is False:
            day["food"] = []
            continue
        meal_plan = {"days": [day]}
        add_extras(
            [{"plan": meal_plan}],
            {
                "city": catalog.cities[city],
                "city_id": city,
                "days": 1,
                "size": revised.size(),
                "needs": revised.needs,
                "food_pref": revised.food_pref,
                "include_food": revised.include_food,
            },
        )
        for note in meal_plan.get("fit_notes", []):
            if note not in plan.setdefault("fit_notes", []):
                plan["fit_notes"].append(note)
    # Intercity lunch suggestions also depend on the former preference.
    plan["on_the_way"] = []


def _unchanged_lead(old: TripPreferences, revised: TripPreferences) -> int:
    """Days at the start of a multi-city trip whose city legs stay exactly as they were."""
    if not revised.multi:
        return 0
    legs = old.multi or [CityDays(city=old.city, days=old.days)]  # one city growing into a route
    kept = 0
    for before, after in zip(legs, revised.multi, strict=False):
        if (before.city, before.days) != (after.city, after.days):
            break
        kept += before.days
    return kept if kept < revised.days else 0


def _splice(plan: dict, revised: TripPreferences, catalog: Catalog, keep: int = 0) -> tuple[dict, TripPreferences]:
    """A route or interest change on a trip under way: keep the days already done (and any leading
    city legs that do not change), rebuild the rest."""
    done = max(adjust.locked_days(plan), keep)
    if done >= revised.days:
        raise ValueError("Those days are already done. Add days first, or change the upcoming ones.")
    visited = _stop_map({"days": plan["days"][:done]})
    revised = revised.model_copy(update={"excluded_places": sorted(set(revised.excluded_places) | visited.keys())})
    built = _new_plan(plan, revised, catalog)
    days = copy.deepcopy(plan["days"][:done])
    for day in days:
        day["items"] = [item for item in day["items"] if not item.get("journey_return")]
    built_rows = {row["day"]: row for row in built["totals"]["per_day"]}
    old_rows = {row["day"]: row for row in plan["totals"]["per_day"]}
    rows = [old_rows[n] for n in range(1, done + 1)]
    rows += [built_rows[n] for n in range(done + 1, len(built["days"]) + 1)]
    built["days"] = days + built["days"][done:]
    totals = built["totals"]
    for key in ("entries", "transport", "jeep", "meals", "stay"):
        totals[key] = sum(row[key] for row in rows)
    totals["per_day"] = rows
    totals["total"] = sum(totals[key] for key in ("entries", "transport", "jeep"))
    for key in ("meals", "stay", "travel_to_city"):
        if key not in totals.get("not_included", {}):
            totals["total"] += totals[key]
    totals.update(counted=totals["total"], left=totals["budget"] - totals["total"])
    totals.update(within=totals["total"] <= totals["budget"], per_person=round(totals["total"] / revised.size()))
    built["execution"] = copy.deepcopy(plan.get("execution") or {})
    return built, revised


def revise_trip(
    plan: dict, prefs: dict, update: TripSettings, catalog: Catalog, *, fit_budget: bool = False
) -> tuple[dict, ReplanDiff]:
    """Apply trip-wide settings, changing as little of the plan as they need."""
    old = TripPreferences(
        **{
            **prefs,
            "city": prefs.get("city_id") or prefs["city"],
            "days": len(plan["days"]),
            "start_date": plan["days"][0]["date"],
        }
    )
    revised, notes = _changes(old, update, catalog)
    removed_before = plan.get("removed_places", [])
    revised = revised.model_copy(update={"excluded_places": sorted(set(revised.excluded_places) | set(removed_before))})
    updated = copy.deepcopy(plan)
    progress = copy.deepcopy(plan.get("execution") or {})
    started = _already_started(plan)
    route_changed = (old.city, old.multi) != (revised.city, revised.multi)
    resized = old.size() != revised.size() or old.travel_mode != revised.travel_mode
    new_hotel = update.hotel_tier is not None or update.no_stay is not None
    new_pace = update.pace is not None or bool(update.needs)
    budget_set = update.budget is not None or update.budget_delta is not None
    rebuild = (
        route_changed
        or old.interests != revised.interests
        or (old.home_city, old.end_city) != (revised.home_city, revised.end_city)
        # a multi-city plan prices each leg while it is built
        or bool(revised.multi and (resized or new_hotel or new_pace))
    )
    affected: set[int] = set()
    hotel = None
    lead = 0
    if rebuild:
        if started and old.home_city != revised.home_city:
            raise ValueError("This trip has already started, so its starting city cannot change.")
        if started and update.destination and adjust.locked_days(plan):
            done = adjust.locked_days(plan)
            if done < revised.days:
                legs = [{"city": old.city, "days": done}, {"city": update.destination, "days": revised.days - done}]
                revised = TripPreferences.model_validate({**revised.model_dump(), "city": old.city, "multi": legs})
        lead = (
            _unchanged_lead(old, revised)
            if old.interests == revised.interests
            and (old.home_city, old.end_city) == (revised.home_city, revised.end_city)
            and not (resized or new_hotel or new_pace)
            else 0
        )
        if started and adjust.locked_days(plan):
            updated, revised = _splice(plan, revised, catalog, keep=lead)
            notes.append("Visited days stay as they are")
        elif lead:
            updated, revised = _splice(plan, revised, catalog, keep=lead)
        else:
            updated = _new_plan(plan, revised, catalog)
            if progress.get("remaining_budget") is not None:
                updated["execution"] = {"remaining_budget": progress["remaining_budget"]}
    else:
        if revised.days > old.days:
            if revised.multi:
                updated, revised = _splice(plan, revised, catalog)
            else:
                _append_same_city(updated, old, revised, catalog)
        elif revised.days < old.days:
            from .contracts import ChangeKind, ChangeRequest
            from .service import apply_change, restore_journey_end

            updated, _ = apply_change(
                plan, prefs, ChangeRequest(kind=ChangeKind.SHORTEN_TRIP, days_to_keep=revised.days), catalog
            )
            restore_journey_end(plan, updated)
        current = operational_prefs(prefs, revised.model_dump(mode="json"))
        hotel = updated.get("totals", {}).get("hotel", "budget")
        if resized:
            affected |= adjust.reprice(updated, current, catalog)
        if new_hotel:
            hotel = revised.hotel_tier or hotel
            affected |= {day["day"] for day in updated["days"]}
        if new_pace:
            lighter = update.pace == "relaxed" or bool({"kids", "elderly"} & set(update.needs or []))
            if update.pace != "balanced":
                adjust.set_pace(updated, current, catalog, lighter)
            affected |= {day["day"] for day in updated["days"]}
        if budget_set and fit_budget and not revised.multi:
            updated.setdefault("totals", {})["hotel"] = hotel
            trial = copy.deepcopy(updated)
            fitted = adjust.fit_budget(trial, current, catalog)
            if fitted:
                updated, (_, fit_notes, hotel) = trial, fitted
                notes += fit_notes
                affected |= {day["day"] for day in updated["days"]}
            else:
                floor = _lowest_total(trial, current, catalog)
                rebuilt = None
                if not started:
                    try:
                        rebuilt = _new_plan(plan, revised, catalog)
                    except ValueError:
                        rebuilt = None
                if rebuilt is None:
                    days = len(updated["days"])
                    raise ValueError(
                        f"Rs {revised.budget:,} is too little for this {days}-day trip: even with the cheapest "
                        f"hotel and one place a day it costs about Rs {floor:,}. Try a budget of at least "
                        f"Rs {floor:,}, or make the trip shorter. Your plan is unchanged."
                    )
                updated = rebuilt
                hotel = None
                affected |= set(range(1, revised.days + 1))
                notes.append("Rebuild the itinerary to fit the lower budget")

    updated_food = not rebuild and (old.food_pref, old.include_food) != (revised.food_pref, revised.include_food)
    if updated_food:
        done = adjust.locked_days(updated)
        locked = {day["day"] for day in updated["days"][:done]}
        cities = (
            [leg.city for leg in revised.multi for _ in range(leg.days)]
            if revised.multi
            else [revised.city] * revised.days
        )
        _refresh_food(updated, revised, catalog, cities, locked)

    if hotel and "totals" in updated:
        updated["totals"] = {**updated["totals"], "hotel": hotel}
    for key in ("removed_places", "cost_choices"):
        if key in plan:
            updated[key] = copy.deepcopy(plan[key])
    # removed places are remembered on the plan, not in the saved preferences
    revised = revised.model_copy(update={"excluded_places": old.excluded_places})
    updated[PREFERENCES_KEY] = revised.model_dump(mode="json")
    updated["trip_city_name"] = (
        " + ".join(catalog.cities[leg.city]["name"] for leg in revised.multi)
        if revised.multi
        else catalog.cities[revised.city]["name"]
    )
    old_stops, new_stops = _stop_map(plan), _stop_map(updated)
    if rebuild:
        affected = set() if started else set(range(lead + 1, revised.days + 1))
    elif updated_food:
        affected = set(range(1, revised.days + 1))
    affected |= set(range(old.days + 1, revised.days + 1))
    return updated, ReplanDiff(
        affected_days=sorted(day for day in affected if day <= revised.days),
        added_days=list(range(old.days + 1, revised.days + 1)),
        removed_days=list(range(revised.days + 1, old.days + 1)),
        added=[name for stop, name in new_stops.items() if stop not in old_stops],
        removed=[name for stop, name in old_stops.items() if stop not in new_stops],
        trip_budget=revised.budget if budget_set else None,
        settings=notes,
        reason="trip_settings",
        allow_over_budget=not budget_set
        and (resized or new_hotel or update.days is not None or bool(update.days_delta)),
    )
