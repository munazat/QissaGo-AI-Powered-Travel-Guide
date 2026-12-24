from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agents import costs
from app.agents.budget import counts_food, counts_stay, counts_travel, jeep_days, per_day, trip_totals
from app.agents.intake.agent import IN_CITY_KM, PACE
from app.agents.multi_city import SUM_KEYS
from app.agents.orchestrator import plan_stats
from app.db.models import Itinerary, ItineraryVersion, ReplanRequest, User
from app.db.session import get_db
from app.replanning.contracts import ChangeKind, ChangeRequest, ReplanClarification, ReplanDiff, StopLookupError
from app.replanning.conversation import contextual_text, conversational_reply, follow_up, lighten_day
from app.replanning.interpretation import interpret_changes
from app.replanning.parser import UnsupportedReplanWording, _normalise
from app.replanning.service import apply_changes, city_for_day, reroute_from_current_location, restore_journey_end
from app.replanning.trip_language import itinerary_changes
from app.replanning.trip_updates import PREFERENCES_KEY, operational_prefs
from app.replanning.understand import (
    Ask,
    answer,
    ask_model,
    rain_offer,
    read_offline,
    rescue,
    small_talk,
    to_changes,
)
from app.schemas.preferences import TripPreferences
from app.schemas.replanning import (
    ProgressBody,
    ReplanBody,
    ReplanChatBody,
    ReplanChatResponse,
    ReplanResponse,
    RestoreBody,
    VersionResponse,
    WeatherSuggestionResponse,
)
from app.services.catalog import Catalog
from app.services.geo import haversine_km
from app.services.llm import LLM
from app.services.plan_text import template

from .deps import catalog, current_user, llm

router = APIRouter(prefix="/itineraries", tags=["replanning"])


def _owned(db: Session, itinerary_id: str, user: User, *, lock: bool = False) -> Itinerary:
    query = db.query(Itinerary).filter(Itinerary.id == itinerary_id, Itinerary.user_id == user.id)
    if lock:
        query = query.with_for_update()
    itinerary = query.one_or_none()
    if itinerary is None:
        raise HTTPException(404, "Itinerary not found")
    return itinerary


def _prefs(itinerary: Itinerary) -> dict:
    prefs = copy.deepcopy(itinerary.preferences)
    prefs["city_id"] = itinerary.city_id
    prefs["city"] = itinerary.city_id
    prefs["size"] = (
        TripPreferences(group_type=prefs.get("group_type"), group_size=prefs.get("group_size")).size()
        if prefs.get("group_type")
        else prefs.get("group_size") or 1
    )
    prefs["days"] = itinerary.days
    prefs["day_start"] = (
        "11:00" if "late_start" in prefs.get("needs", []) else PACE.get(prefs.get("pace"), PACE["balanced"])["start"]
    )
    prefs.update(itinerary.plan.get("cost_choices", {}))  # "do not include fuel" and the like
    return prefs


def _execution(itinerary: Itinerary) -> dict:
    return copy.deepcopy(itinerary.plan.get("execution", {}))


def _invalid_replan(exc: ValueError) -> HTTPException:
    if isinstance(exc, ReplanClarification):
        return HTTPException(
            400,
            {"message": str(exc), "choices": [choice.model_dump(mode="json") for choice in exc.choices]},
        )
    return HTTPException(400, str(exc))


def _multi_city_totals(plan: dict, prefs: dict, cat: Catalog, diff: ReplanDiff) -> dict:
    old = plan["totals"]
    original_rows = {row["day"]: row for row in old["per_day"]}
    affected = set(diff.affected_days)
    new_last_day = prefs["days"] if diff.removed_days else None
    if new_last_day is not None:
        affected.add(new_last_day)
    rebuilt = []
    jeep = jeep_days(plan["days"])
    for day in plan["days"]:
        number = day["day"]
        previous = original_rows[number]
        if number not in affected:
            rebuilt.append(previous)
            continue
        city = cat.cities[city_for_day(prefs, number)]
        row = per_day([day], {**prefs, "city": city}, old["hotel"], jeep)[0]
        # Keep the stay from the leg, including any transfer-night pricing.
        row["stay"] = 0 if number == new_last_day else previous["stay"]
        row["total"] = sum(row[k] for k in ("entries", "transport", "jeep", "meals", "stay"))
        rebuilt.append(row)
    sums = {key: sum(row[key] for row in rebuilt) for key in SUM_KEYS if key != "jeep_days"}
    travel = old["travel_to_city"]
    if not counts_stay(prefs):
        sums["stay"] = old["stay"]  # left out of the total; the day rows show no hotel
    food_in = counts_food(prefs)
    not_included = dict(old.get("not_included", {}))
    if not food_in:
        sums["meals"] = sum(
            costs.meals(cat.cities[city_for_day(prefs, day["day"])], 1, prefs["size"]) for day in plan["days"]
        )
        not_included["meals"] = sums["meals"]
    else:
        not_included.pop("meals", None)
    total = sum(sums[k] for k in ("entries", "transport", "jeep"))
    total += (sums["meals"] if food_in else 0) + (sums["stay"] if counts_stay(prefs) else 0)
    total += travel if counts_travel(prefs) else 0
    counted = total
    return {
        **old,
        **sums,
        "jeep_days": len(jeep),
        "per_day": rebuilt,
        "not_included": not_included,
        "total": total,
        "counted": counted,
        "budget": prefs["budget"],
        "left": prefs["budget"] - counted,
        "within": counted <= prefs["budget"],
        "per_person": round(total / prefs["size"]),
    }


def _preview(
    itinerary: Itinerary, body: ReplanBody, cat: Catalog, model: LLM | None = None
) -> tuple[dict, object, object]:
    if body.changes:
        changes = body.changes
    elif body.change:
        changes = [body.change]
    elif actions := read_offline(body.request_text, cat, None):
        try:
            changes = to_changes(actions, itinerary.plan, _prefs(itinerary), cat, None)
        except Ask as asked:
            if asked.reply.choices:
                raise ReplanClarification(asked.reply.message, asked.reply.choices) from None
            raise ValueError(asked.reply.message) from None
    else:
        try:
            changes = itinerary_changes(body.request_text, cat)
        except UnsupportedReplanWording:
            if model is None:
                raise
            changes = interpret_changes(body.request_text, itinerary.plan, _prefs(itinerary), cat, model)
    next_plan, diff = apply_changes(itinerary.plan, _prefs(itinerary), changes, cat, _execution(itinerary))
    if diff.removed_days and len(_prefs(itinerary).get("multi") or []) <= 1:
        restore_journey_end(itinerary.plan, next_plan)
    _refresh_totals(itinerary, next_plan, diff, cat)
    if diff.removed_days or diff.added_days or diff.removed or diff.added:
        city_name = next_plan.get("trip_city_name") or cat.cities[itinerary.city_id]["name"]
        next_plan["overview"] = template(city_name, next_plan["days"])
    return next_plan, diff, changes


def _refresh_totals(itinerary: Itinerary, next_plan: dict, diff: ReplanDiff, cat: Catalog) -> None:
    p = operational_prefs(_prefs(itinerary), next_plan.get(PREFERENCES_KEY, {}))
    p.update(next_plan.get("cost_choices", {}))
    p["days"] = len(next_plan["days"])
    p["city"] = cat.cities[p["city_id"]]
    p["city_names"] = {cid: c.get("name", cid) for cid, c in cat.cities.items()}
    fuel_counted = p.get("include_fuel") is not False
    p["local_rate"] = costs.local_rate(p["city"], p.get("travel_mode", "bus"), p.get("fuel_type"), fuel_counted)
    if p.get("budget") is None:
        p["budget"] = next_plan.get("totals", {}).get("budget", 0)
    if len(p.get("multi") or []) > 1:
        totals = _multi_city_totals(next_plan, p, cat, diff)
    else:
        totals = trip_totals(next_plan["days"], p, next_plan.get("totals", {}).get("hotel", "budget"))
    if diff.trip_budget is not None and not totals["within"]:
        raise ValueError(
            f"The updated trip is estimated at Rs {totals['total']:,}. To use the Rs {diff.trip_budget:,} cap, "
            "include the changes you want to make to reduce the cost."
        )
    remaining_budget = next_plan.get("execution", {}).get("remaining_budget")
    current_total = itinerary.plan.get("totals", {}).get("total", itinerary.total_cost)
    diff.cost_before, diff.cost_after = current_total, totals["total"]
    additional_cost = max(0, totals["total"] - current_total)
    if remaining_budget is not None and additional_cost > remaining_budget:
        raise ValueError(
            f"That change needs Rs {totals['total'] - current_total:,}, but only Rs {remaining_budget:,} remains."
        )
    if remaining_budget is None and not totals["within"] and additional_cost:
        if not diff.allow_over_budget:
            raise ValueError(
                f"That would cost Rs {totals['total']:,}, which is over your Rs {totals['budget']:,} budget. "
                "Raise the budget first, or ask for something cheaper."
            )
        diff.message = f"Heads up: this is Rs {-totals['left']:,} over your budget."

    if remaining_budget is not None:
        totals["budget"] = remaining_budget
        totals["left"] = remaining_budget - additional_cost
        totals["remaining_budget"] = totals["left"]
        totals["within"] = additional_cost <= remaining_budget
        next_plan["execution"]["remaining_budget"] = totals["left"]
    next_plan["totals"] = totals
    stops_per_day = PACE.get(p.get("pace"), PACE["balanced"])["stops"]
    if {"elderly", "kids"}.intersection(p.get("needs", [])):
        stops_per_day = min(stops_per_day, 3)
    p["stops_per_day"] = stops_per_day
    p.setdefault("interests", [])
    cities = {city_for_day(p, day["day"]) for day in next_plan["days"]}
    stats, _ = plan_stats(next_plan["days"], p, totals, [poi for city in cities for poi in cat.pois(city)])
    next_plan["stats"] = {**next_plan.get("stats", {}), **stats}


def _save_version(db: Session, itinerary: Itinerary, cat: Catalog, reason: str) -> int:
    """Keep the plan as it is now, so the change about to be saved can be undone."""
    latest = (
        db.query(ItineraryVersion)
        .filter(ItineraryVersion.itinerary_id == itinerary.id)
        .order_by(ItineraryVersion.version.desc())
        .first()
    )
    number = (latest.version if latest else 0) + 1
    db.add(ItineraryVersion(itinerary_id=itinerary.id, version=number, plan=_snapshot(itinerary, cat), reason=reason))
    return number


def _snapshot(itinerary: Itinerary, cat: Catalog) -> dict:
    snapshot = copy.deepcopy(itinerary.plan)
    snapshot[PREFERENCES_KEY] = copy.deepcopy(itinerary.preferences)
    snapshot.setdefault(
        "trip_city_name", " + ".join(snapshot.get("cities") or []) or cat.cities[itinerary.city_id]["name"]
    )
    return snapshot


def _preview_token(itinerary: Itinerary, plan: dict) -> str:
    scheduled = [
        [[item.get(key) for key in ("kind", "id", "title", "start", "end", "lat", "lon")] for item in day["items"]]
        for day in plan["days"]
    ]
    values = (
        itinerary.plan,
        itinerary.preferences,
        scheduled,
        plan["totals"],
        plan.get(PREFERENCES_KEY),
        plan.get("execution"),
    )
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _store_plan(itinerary: Itinerary, plan: dict) -> None:
    preferences = copy.deepcopy(plan.get(PREFERENCES_KEY) or itinerary.preferences)
    day_count = len(plan["days"])
    preferences["days"] = day_count
    if legs := preferences.get("multi"):
        legs[-1]["days"] = day_count - sum(leg["days"] for leg in legs[:-1])
    if PREFERENCES_KEY in plan:
        plan[PREFERENCES_KEY] = preferences
    itinerary.plan = plan
    itinerary.preferences = preferences
    itinerary.days = day_count
    itinerary.city_id = preferences.get("city") or itinerary.city_id
    itinerary.start_date = dt.date.fromisoformat(plan["days"][0]["date"])
    itinerary.total_cost = plan.get("totals", {}).get("total", itinerary.total_cost)


@router.post("/{itinerary_id}/replan", response_model=ReplanResponse)
def replan(
    itinerary_id: str,
    body: ReplanBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
) -> ReplanResponse:
    itinerary = _owned(db, itinerary_id, user, lock=True)
    try:
        next_plan, diff, changes = _preview(itinerary, body, cat)
    except ValueError as exc:
        raise _invalid_replan(exc) from exc

    if body.preview_token and body.preview_token != _preview_token(itinerary, next_plan):
        raise HTTPException(
            409, "The plan changed after you saw the preview. Send the request again to review the current plan."
        )
    version_number = _save_version(db, itinerary, cat, body.request_text)
    request = ReplanRequest(
        itinerary_id=itinerary.id,
        user_id=user.id,
        request_text=body.request_text,
        parsed_change={"changes": [change.model_dump(mode="json") for change in changes]},
        status="applied",
    )
    db.add(request)
    _store_plan(itinerary, next_plan)
    db.commit()
    return ReplanResponse(
        itinerary_id=itinerary.id,
        version=version_number,
        plan=next_plan,
        diff=diff,
        trace=[{"agent": "Replanning Agent", "message": f"Updated day(s): {diff.affected_days}"}],
    )


@router.post("/{itinerary_id}/replan/preview", response_model=ReplanResponse)
def replan_preview(
    itinerary_id: str,
    body: ReplanBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
    model: LLM = Depends(llm),
) -> ReplanResponse:
    itinerary = _owned(db, itinerary_id, user)
    try:
        next_plan, diff, changes = _preview(itinerary, body, cat, model)
    except ValueError as exc:
        raise _invalid_replan(exc) from exc
    return ReplanResponse(
        itinerary_id=itinerary.id,
        version=0,
        plan=next_plan,
        diff=diff,
        resolved_changes=changes,
        preview_token=_preview_token(itinerary, next_plan),
        trace=[{"agent": "Replanning Agent", "message": "Preview only; no changes were saved."}],
    )


def _with_live_origin(
    body: ReplanChatBody, itinerary: Itinerary, prefs: dict, edits: list[ChangeRequest], cat: Catalog
) -> list[ChangeRequest]:
    number, point = body.selected_day, body.location
    if number is None or point is None or number > itinerary.days or len(edits) >= 10:
        return edits
    if not itinerary.plan.get("execution", {}).get("uses_live_location"):
        return edits
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).date().isoformat()
    if itinerary.plan["days"][number - 1]["date"] != today:
        return edits
    if any(edit.kind in (ChangeKind.TRIP_SETTINGS, ChangeKind.SHORTEN_TRIP, ChangeKind.DAY_ENDPOINT) for edit in edits):
        return edits
    if not any(
        edit.kind in (ChangeKind.ADD, ChangeKind.REMOVE, ChangeKind.MOVE, ChangeKind.VISIT_DURATION)
        and (edit.day == number or edit.target_day == number)
        for edit in edits
    ):
        return edits
    city = cat.cities[city_for_day(prefs, number)]
    if haversine_km(point.lat, point.lon, city["lat"], city["lon"]) > IN_CITY_KM:
        return edits
    return [*edits, ChangeRequest(kind=ChangeKind.ROUTE_LOCATION, day=number, location=point)]


@router.post("/{itinerary_id}/replan/chat", response_model=ReplanChatResponse)
def replan_chat(
    itinerary_id: str,
    body: ReplanChatBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
    model: LLM = Depends(llm),
) -> ReplanChatResponse:
    itinerary = _owned(db, itinerary_id, user)
    try:
        prefs = _prefs(itinerary)
        text = _normalise(body.request_text)
        if re.search(
            r"\b(?:from|use|share)\s+(?:my\s+)?(?:current\s+)?location\b|\bfrom where i am\b|\b(?:start|route|reroute|begin|leave)(?:\s+me)?\s+from here\b",
            text,
        ):
            if re.search(r"\b(?:do not|don't|never|no longer|rather not)\b", text):
                return ReplanChatResponse(message="I’ll keep your route as it is.")
            if re.search(r"\b(?:remove|skip|add|move|shorten|delay|clear)\b", text):
                return ReplanChatResponse(
                    message="I can route the day from your location and preview itinerary edits separately. Your plan is unchanged."
                )
            day_match = re.search(r"\bday\s+(\d+)\b", _normalise(contextual_text(body, itinerary.plan)))
            day = int(day_match[1]) if day_match else (body.selected_day or 1)
            if day < 1 or day > itinerary.days:
                raise ValueError("That day is outside this itinerary.")
            return ReplanChatResponse(share_location_day=day)

        def preview(edits):
            edits = _with_live_origin(body, itinerary, prefs, edits, cat)
            if offer := rain_offer(edits, itinerary.plan, prefs, cat, body.selected_day):
                raise Ask(offer.message or "", offer.choices)
            try:
                return _preview(itinerary, ReplanBody(request_text=body.request_text, changes=edits), cat)
            except ValueError as exc:
                if offer := rescue(edits, exc, itinerary.plan, prefs, cat, body.selected_day):
                    raise Ask(offer.message or "", offer.choices) from exc
                raise

        guided_proposal = None
        understood = None
        if getattr(model, "name", "") == "gemini":
            understood = ask_model(body, itinerary.plan, prefs, cat, model)
        if understood is not None:  # the model read it; the app checks, applies and replies
            if understood.intent != "change" or not understood.actions:
                return answer(understood, itinerary.plan, body.selected_day)
            edits = to_changes(understood.actions, itinerary.plan, prefs, cat, body.selected_day)
            next_plan, diff, changes = preview(edits)
        else:
            guided_proposal = lighten_day(body, itinerary.plan)
            proposal = (
                guided_proposal
                if guided_proposal is not None
                else conversational_reply(body, itinerary.plan, prefs, cat)
            )
            try:
                if proposal is None:
                    if reply := small_talk(body.request_text, itinerary.plan, body.selected_day):
                        return reply
                    message = contextual_text(body, itinerary.plan)
                    if actions := read_offline(message, cat, body.selected_day):
                        proposal = to_changes(actions, itinerary.plan, prefs, cat, body.selected_day)
                    else:
                        proposal = itinerary_changes(message, cat, selected_day=body.selected_day)
                if isinstance(proposal, ReplanChatResponse):
                    return proposal
                next_plan, diff, changes = preview(proposal)
            except (UnsupportedReplanWording, StopLookupError) as unread:
                if isinstance(unread, StopLookupError) and getattr(model, "name", "") in ("none", "ollama"):
                    return ReplanChatResponse(message=f"{unread} Your plan is unchanged.")
                proposal = follow_up(body, itinerary.plan, prefs, cat, model)
                if isinstance(proposal, ReplanChatResponse):
                    return proposal
                next_plan, diff, changes = preview(proposal)
    except Ask as asked:
        return asked.reply
    except ValueError as exc:
        raise _invalid_replan(exc) from exc
    return ReplanChatResponse(
        lighter_day=body.lighter_day if guided_proposal is not None else None,
        preview=ReplanResponse(
            itinerary_id=itinerary.id,
            version=0,
            plan=next_plan,
            diff=diff,
            resolved_changes=changes,
            preview_token=_preview_token(itinerary, next_plan),
            trace=[],
        ),
    )


@router.get("/{itinerary_id}/progress")
def progress(itinerary_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    itinerary = _owned(db, itinerary_id, user)
    return _execution(itinerary)


@router.get("/{itinerary_id}/replan/history")
def replan_history(itinerary_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    _owned(db, itinerary_id, user)
    rows = (
        db.query(ReplanRequest)
        .filter(ReplanRequest.itinerary_id == itinerary_id, ReplanRequest.user_id == user.id)
        .order_by(ReplanRequest.created_at.asc())
        .all()
    )
    return [
        {
            "request_text": row.request_text,
            "parsed_change": row.parsed_change or {},
            "status": row.status,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.put("/{itinerary_id}/progress")
def update_progress(
    itinerary_id: str,
    body: ProgressBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
) -> dict:
    itinerary = _owned(db, itinerary_id, user, lock=True)
    if body.day > itinerary.days:
        raise HTTPException(400, "That day is outside this itinerary.")
    known = {
        item.get("id")
        for day in itinerary.plan.get("days", [])
        for item in day.get("items", [])
        if item.get("kind") == "stop"
    }
    requested = set(body.completed_stop_ids) | set(body.skipped_stop_ids)
    unknown = requested - known
    if unknown:
        raise HTTPException(400, f"Unknown stop(s) for day {body.day}: {', '.join(sorted(unknown))}")
    execution = _execution(itinerary)
    if execution.get("day") != body.day:
        for key in ("current_lat", "current_lon", "current_time"):
            execution.pop(key, None)
    updates = body.model_dump(exclude_none=True, exclude={"reroute"})
    if body.reroute:
        for field in {"completed_stop_ids", "skipped_stop_ids"} - body.model_fields_set:
            updates.pop(field)
    execution.update(updates)
    plan = {**itinerary.plan, "execution": execution}
    if body.reroute:
        if body.current_lat is None or body.current_lon is None:
            raise HTTPException(400, "Share both location coordinates to update the route.")
        plan = copy.deepcopy(plan)
        plan["execution"]["uses_live_location"] = True
        if plan["days"][body.day - 1]["date"] != dt.date.today().isoformat():
            plan["execution"].pop("current_time", None)
        try:
            reroute_from_current_location(plan, body.day, _prefs(itinerary), cat)
            _refresh_totals(itinerary, plan, ReplanDiff(affected_days=[body.day], reason="reroute"), cat)
        except ValueError as exc:
            raise _invalid_replan(exc) from exc
        if [d["items"] for d in plan["days"]] != [d["items"] for d in itinerary.plan["days"]]:
            _save_version(db, itinerary, cat, f"Route day {body.day} from my location")
    _store_plan(itinerary, plan)
    db.commit()
    if body.reroute:
        return {**plan["execution"], "plan": plan}
    return execution


@router.get("/{itinerary_id}/versions", response_model=list[VersionResponse])
def versions(
    itinerary_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[VersionResponse]:
    _owned(db, itinerary_id, user)
    rows = (
        db.query(ItineraryVersion)
        .filter(ItineraryVersion.itinerary_id == itinerary_id)
        .order_by(ItineraryVersion.version.desc())
        .all()
    )
    return [
        VersionResponse(id=row.id, version=row.version, plan=row.plan, reason=row.reason, created_at=row.created_at)
        for row in rows
    ]


@router.post("/{itinerary_id}/versions/restore", response_model=ReplanResponse)
def restore(
    itinerary_id: str,
    body: RestoreBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
) -> ReplanResponse:
    itinerary = _owned(db, itinerary_id, user, lock=True)
    version = (
        db.query(ItineraryVersion)
        .filter(ItineraryVersion.itinerary_id == itinerary_id, ItineraryVersion.version == body.version)
        .first()
    )
    if not version:
        raise HTTPException(404, "Itinerary version not found")
    latest = (
        db.query(ItineraryVersion)
        .filter(ItineraryVersion.itinerary_id == itinerary.id)
        .order_by(ItineraryVersion.version.desc())
        .first()
    )
    next_number = (latest.version if latest else 0) + 1
    db.add(
        ItineraryVersion(
            itinerary_id=itinerary.id,
            version=next_number,
            plan=_snapshot(itinerary, cat),
            reason=f"Restored version {body.version}",
        )
    )
    restored = copy.deepcopy(version.plan)
    if PREFERENCES_KEY not in restored:
        later = (
            db.query(ItineraryVersion)
            .filter(ItineraryVersion.itinerary_id == itinerary.id, ItineraryVersion.version > version.version)
            .order_by(ItineraryVersion.version)
        )
        if baseline := next((row.plan for row in later if PREFERENCES_KEY in row.plan), None):
            restored[PREFERENCES_KEY] = copy.deepcopy(baseline[PREFERENCES_KEY])
            restored["trip_city_name"] = baseline.get("trip_city_name", "")
    _store_plan(itinerary, restored)
    db.commit()
    return ReplanResponse(
        itinerary_id=itinerary.id,
        version=next_number,
        plan=itinerary.plan,
        diff={"affected_days": [], "reason": f"restore:{body.version}"},
        trace=[{"agent": "Replanning Agent", "message": f"Restored version {body.version}"}],
    )


@router.get("/{itinerary_id}/weather-suggestions", response_model=WeatherSuggestionResponse)
def weather_suggestions(
    itinerary_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
) -> WeatherSuggestionResponse:
    itinerary = _owned(db, itinerary_id, user)
    suggestions = []
    days = itinerary.plan.get("days", [])
    scheduled = {item["id"] for day in days for item in day.get("items", []) if item.get("kind") == "stop"}
    execution = _execution(itinerary)
    locked = set(execution.get("completed_stop_ids", [])) | set(execution.get("skipped_stop_ids", []))
    for day in days:
        weather = day.get("weather", {})
        if not weather.get("rainy"):
            continue
        for stop in day.get("items", []):
            if stop.get("kind") != "stop" or not stop.get("outdoor") or stop["id"] in locked:
                continue
            replacement = next(
                (
                    p
                    for p in cat.pois(stop.get("city_id", itinerary.city_id))
                    if not p["outdoor"] and p["id"] not in scheduled
                ),
                None,
            )
            suggestions.append(
                {
                    "day": day["day"],
                    "stop_id": stop["id"],
                    "stop_name": stop["name"],
                    "message": f"Rain is likely on day {day['day']}; consider replacing {stop['name']}.",
                    "suggested_place_id": replacement["id"] if replacement else None,
                    "suggested_place_name": replacement["name"] if replacement else None,
                }
            )
    return WeatherSuggestionResponse(suggestions=suggestions)
