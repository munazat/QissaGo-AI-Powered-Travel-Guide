"""Follow-up turns for the itinerary replanning screen."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.schemas.replanning import LighterDay, ReplanChatBody, ReplanChatResponse
from app.services.catalog import Catalog
from app.services.llm import LLM, may_edit_plans

from .contracts import ChangeKind, ChangeRequest, ReplanClarification, TripSettings
from .interpretation import _grounded
from .parser import _NUMBER_WORDS, _normalise, parse_changes
from .service import _clean_place, apply_changes, city_for_day


class ModelEdit(BaseModel):
    kind: Literal[
        "remove",
        "add",
        "move",
        "mark_visited",
        "mark_skipped",
        "clear_stops",
        "start_later",
        "update_budget",
        "shorten_trip",
        "trip_settings",
        "day_endpoint",
        "visit_duration",
    ]
    day: int | None = None
    place_id: str | None = None
    target_day: int | None = None
    days_to_keep: int | None = None
    minutes: int | None = None
    budget_amount: int | None = None
    trip: TripSettings | None = None
    endpoint: Literal["start", "end"] | None = None
    visit_minutes: int | None = None


NOT_SAFE = "I couldn’t work out a safe edit from that message. Your itinerary is unchanged."


class ModelReply(BaseModel):
    question: str = Field(default="", max_length=220)
    changes: list[ModelEdit] = Field(default_factory=list, max_length=10)
    lighter_day: LighterDay | None = None


def lighten_day(
    body: ReplanChatBody, plan: dict, *, recognized_goal: bool = False
) -> ReplanChatResponse | list[ChangeRequest] | None:
    text = _normalise(body.request_text)
    goal = recognized_goal or re.search(
        r"\b(?:fewer|less)\s+(?:stops|places|activities)\b|"
        r"\b(?:less packed|less busy|too packed|too busy|too many stops|lighter|slow down)\b|\bmake\b[^.!?]{0,40}\beasier\b",
        text,
    )
    explicit = re.search(r"\b(?:remove|delete|skip|clear|add|find|move|shift|start|budget|visited|delay)\b", text)
    if not recognized_goal and (explicit or (not goal and body.lighter_day is None)):
        return None

    days = {day["day"]: day for day in plan["days"]}
    day_number = _day_reference(text, list(days.values()), body.selected_day)
    if body.lighter_day is not None and body.lighter_day.day is None:
        if bare := re.fullmatch(r"(\d+)[.!]?", text):
            day_number = int(bare[1])
    if day_number is None and not re.search(r"\b(?:today|tomorrow|yesterday)\b", text) and len(days) == 1:
        day_number = next(iter(days))
    if day_number not in days:
        return ReplanChatResponse(message="Which day would you like to make lighter?", lighter_day=LighterDay())

    progress = plan.get("execution") or {}
    locked = set(progress.get("completed_stop_ids", [])) | set(progress.get("skipped_stop_ids", []))
    stops = [item for item in days[day_number]["items"] if item["kind"] == "stop" and item["id"] not in locked]
    if len(stops) <= 1:
        return ReplanChatResponse(message=f"Day {day_number} already has {len(stops)} upcoming stops.")
    stop = min(reversed(stops), key=lambda item: item.get("priority", 0))
    return [ChangeRequest(kind=ChangeKind.REMOVE, day=day_number, place_id=stop["id"])]


def _day_reference(text: str, days: list[dict], selected: int | None = None) -> int | None:
    if match := re.search(r"\bday\s+(\d+)\b", text):
        return int(match[1])
    if re.search(r"\b(?:today|tomorrow|yesterday)\b", text):
        today = datetime.now(timezone(timedelta(hours=5))).date()
        offset = 1 if "tomorrow" in text else -1 if "yesterday" in text else 0
        date = (today + timedelta(days=offset)).isoformat()
        return next((day["day"] for day in days if day.get("date") == date), None)
    return selected


def conversational_reply(body: ReplanChatBody, plan: dict, prefs: dict, catalog: Catalog):
    """Handle itinerary questions and replies that refer to a prior turn."""
    text = _normalise(body.request_text)
    days = plan["days"]
    previous = body.messages[-1].text if body.messages and body.messages[-1].role == "assistant" else ""
    if "how many days" in previous.lower():
        if match := re.fullmatch(r"(?:just |only |keep )?(\d+|one|two|three|four)(?: days?)?(?: please)?[.!]*", text):
            count = int(match[1]) if match[1].isdigit() else _NUMBER_WORDS[match[1]]
            return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP, days_to_keep=count)]
    if previous.startswith("Which stop") and len(body.messages) >= 2:
        question_about = body.messages[-2]
        if question_about.role == "user":
            try:
                apply_changes(plan, prefs, parse_changes(question_about.text), catalog)
            except ReplanClarification as e:
                reply = _clean_place(re.sub(r"^(?:(?:actually|i meant|please|remove|skip)\s+)+", "", text))
                if reply in ("first", "second", "third"):
                    index = _NUMBER_WORDS[reply] - 1
                    return e.choices[index].changes if index < len(e.choices) else None
                matches = [
                    choice for choice in e.choices if reply and f" {reply} " in f" {_clean_place(choice.label)} "
                ]
                if len(matches) == 1:
                    return matches[0].changes
            except ValueError:
                pass
    if body.draft and "keep" in text:
        if match := re.search(r"\bkeep\s+(.+?)(?:\s+after all)?[.!]*$", text):
            query = _clean_place(match[1])
            places = {
                stop["id"]: _clean_place(stop["name"])
                for day in days
                for stop in day["items"]
                if stop["kind"] == "stop"
            }
            undo = [
                change
                for change in body.draft
                if change.kind == ChangeKind.REMOVE
                and change.place_id in places
                and query
                and f" {query} " in f" {places[change.place_id]} "
            ]
            if len(undo) == 1:
                changes = [change for change in body.draft if change is not undo[0]]
                return changes or ReplanChatResponse(message="Okay, I’ll keep that stop. No changes were saved.")
    if re.search(r"\b(?:how (?:much|many)|what(?:'s| is| are)|show me|tell me)\b", text):
        if re.search(r"\b(?:budget|money|cost|spend|left)\b", text) and not re.search(
            r"\b(?:remove|add|reduce|set)\b", text
        ):
            totals = plan.get("totals", {})
            remaining = plan.get("execution", {}).get("remaining_budget", totals.get("left"))
            if remaining is not None:
                total = f" The estimated total is Rs {totals['total']:,}." if "total" in totals else ""
                return ReplanChatResponse(message=f"Your plan shows Rs {remaining:,} remaining.{total}")
        day_number = _day_reference(text, days, body.selected_day)
        if day_number is not None and re.search(r"\b(?:on day|today|tomorrow|stops|visiting|scheduled)\b", text):
            day = next((day for day in days if day["day"] == day_number), None)
            if day:
                names = [item["name"] for item in day["items"] if item["kind"] == "stop"]
                return ReplanChatResponse(
                    message=f"Day {day_number} has " + (", ".join(names) + "." if names else "no scheduled stops.")
                )
    if re.search(r"\b(?:shorten|shorter trip|fewer days)\b", text) and not re.search(r"\b(?:\d+|last|final)\b", text):
        return ReplanChatResponse(message="How many days would you like to keep?")
    return None


def contextual_text(body: ReplanChatBody, plan: dict) -> str:
    text = _normalise(body.request_text)
    if relative := re.search(r"\b(?:today|tomorrow|yesterday|this day)\b", text):
        day = _day_reference(relative[0], plan["days"], body.selected_day)
        if day is None:
            raise ValueError(f"{relative[0].capitalize()} isn’t a scheduled day on this trip.")
        return re.sub(rf"(?:\bon\s+)?\b{relative[0]}\b", f"on Day {day}", body.request_text, flags=re.I)
    return body.request_text


def follow_up(
    body: ReplanChatBody, plan: dict, prefs: dict, catalog: Catalog, model: LLM
) -> ReplanChatResponse | list[ChangeRequest]:
    if not may_edit_plans(model):
        return ReplanChatResponse(message=NOT_SAFE)
    progress = plan.get("execution", {})
    locked = set(progress.get("completed_stop_ids", [])) | set(progress.get("skipped_stop_ids", []))
    days = {}
    available = {}
    for day in plan["days"]:
        number = day["day"]
        city = city_for_day(prefs, number)
        if city not in available:
            available[city] = {poi["id"]: poi["name"] for poi in catalog.pois(city)}
        days[number] = {
            "date": day.get("date"),
            "city": city,
            "scheduled": {stop["id"]: stop["name"] for stop in day["items"] if stop["kind"] == "stop"},
            "available": available[city],
        }
    system = (
        "Propose travel itinerary edits from the latest message. Use only supplied stop IDs. "
        "Remove a stop only when requested. Include the stop's place_id and day. Add from available places. "
        "For shorten_trip use days_to_keep or day. For a lighter day use lighter_day. "
        "For trip_settings use only the explicitly requested fields in trip. Use city IDs from cities. "
        "For day_endpoint use endpoint and place_id. For visit_duration use visit_minutes. "
        "If the request is unclear, ask a short question. Never claim you saved an edit."
    )
    text = _clean_place(body.request_text)
    words = set(text.split()) - {"the", "on", "to", "for", "a", "an", "i", "we", "is", "of", "day", "it"}
    candidates = {}
    for city, places in available.items():
        ranked = sorted(
            places.items(),
            key=lambda place: len(words & set(_clean_place(place[1]).split())),
            reverse=True,
        )
        candidates[city] = dict(ranked[:8])
    data = json.dumps(
        {
            "days": {number: day["scheduled"] for number, day in days.items()},
            "cities": {cid: city["name"] for cid, city in catalog.cities.items()},
            "interests": sorted(catalog.interests),
            "available_by_city": candidates,
            "locked": sorted(locked),
            "selected_day": body.selected_day,
            "recent": [(message.role, message.text) for message in body.messages],
            "draft": [change.model_dump(exclude_none=True, mode="json") for change in body.draft],
            "latest_message": body.request_text,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    result = model.generate_json(system, data, ModelReply.model_json_schema(), timeout=52)
    if result is not None:
        try:
            reply = ModelReply.model_validate(result)
            changes = []
            for edit in reply.changes:
                required_fields = {
                    "move": ("target_day",),
                    "shorten_trip": ("days_to_keep",),
                    "start_later": ("minutes",),
                    "update_budget": ("budget_amount",),
                    "trip_settings": ("trip",),
                    "day_endpoint": ("endpoint",),
                    "visit_duration": ("visit_minutes",),
                }
                supported = {"kind", "day", "place_id", *required_fields.get(edit.kind, ())}
                resolved = edit.model_dump(include=supported, exclude_none=True)
                place = edit.place_id
                if not place and edit.kind in {"remove", "mark_visited", "mark_skipped"}:
                    requested_day = _day_reference(_normalise(body.request_text), plan["days"])
                    mentioned = {
                        (number, stop_id)
                        for number, day in days.items()
                        for stop_id, name in day["scheduled"].items()
                        if (requested_day is None or requested_day == number)
                        and f" {_clean_place(name)} " in f" {text} "
                    }
                    if len(mentioned) == 1:
                        resolved["day"], resolved["place_id"] = mentioned.pop()
                        place = resolved["place_id"]
                if "day" not in resolved and place:
                    collection = "available" if edit.kind in ("add", "day_endpoint") else "scheduled"
                    locations = [number for number, day in days.items() if place in day[collection]]
                    if len(locations) == 1:
                        resolved["day"] = locations[0]
                    elif body.selected_day in locations:
                        resolved["day"] = body.selected_day
                changes.append(ChangeRequest.model_validate(resolved))
        except ValidationError:
            pass
        else:
            if reply.lighter_day is not None and not reply.changes:
                guided = lighten_day(
                    body.model_copy(update={"lighter_day": reply.lighter_day}), plan, recognized_goal=True
                )
                if guided is not None:
                    return guided
            if changes and all(_valid_conversation_edit(change, days, catalog) for change in changes):
                return changes
            if not reply.changes and reply.question.strip():
                return ReplanChatResponse(message=reply.question.strip())
    return ReplanChatResponse(message=NOT_SAFE)


def _valid_conversation_edit(change: ChangeRequest, days: dict[int, dict], catalog: Catalog) -> bool:
    if change.kind == ChangeKind.TRIP_SETTINGS and change.trip is not None:
        trip = change.trip
        cities = (trip.destination, trip.append_city, trip.remove_city, trip.departure_city, trip.arrival_city)
        return (
            all(city is None or city in catalog.cities for city in cities)
            and set(trip.interests or ()) <= catalog.interests.keys()
        )
    if change.kind in (ChangeKind.DAY_ENDPOINT, ChangeKind.VISIT_DURATION):
        if change.day not in days:
            return False
        accepted = "available" if change.kind == ChangeKind.DAY_ENDPOINT else "scheduled"
        return change.place_id in days[change.day][accepted]
    return _grounded(change, days)
