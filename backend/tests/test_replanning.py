from __future__ import annotations

import copy
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from app.api import replanning
from app.api.deps import llm
from app.db.models import Itinerary
from app.db.session import SessionLocal, engine
from app.main import app
from app.replanning.contracts import ChangeKind, ChangeRequest, ReplanClarification
from app.replanning.parser import parse_change, parse_changes
from app.replanning.service import _reschedule, apply_change, apply_changes
from app.replanning.trip_language import itinerary_changes
from app.schemas.replanning import ReplanBody
from app.services.catalog import Catalog, load_catalog
from app.services.llm import FakeLLM
from app.services.plan_extras import after_last_meal


def _generated_itinerary(client, auth, **preferences) -> dict:
    response = client.post(
        "/api/v1/itineraries/generate",
        headers=auth,
        json={
            "preferences": {
                "city": "lahore",
                "start_date": "2099-01-10",
                "days": 2,
                "budget": 500000,
                "group_type": "solo",
                "group_size": 1,
                "interests": ["history"],
                **preferences,
            }
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["itineraries"][0]


def _first_stop(plan: dict) -> dict:
    return next(item for day in plan["days"] for item in day["items"] if item.get("kind") == "stop")


def _catalog() -> Catalog:
    return Catalog(
        cities={
            "lahore": {
                "id": "lahore",
                "transport_per_km": 10,
                "speed_kmh": 24,
                "road_factor": 1.35,
            }
        },
        pois_by_city={
            "lahore": [
                {
                    "id": "lhr_museum",
                    "name": "Museum",
                    "category": "museum",
                    "tags": ["history"],
                    "lat": 31.52,
                    "lon": 74.34,
                    "minutes": 60,
                    "open": "09:00",
                    "close": "18:00",
                    "best_time": "morning",
                    "outdoor": False,
                    "priority": 2,
                }
            ]
        },
    )


def _stop(stop_id: str, name: str) -> dict:
    return {
        "kind": "stop",
        "id": stop_id,
        "name": name,
        "lat": 31.52,
        "lon": 74.34,
        "minutes": 60,
        "open": "09:00",
        "close": "18:00",
        "best_time": "morning",
        "outdoor": False,
        "tags": ["history"],
        "priority": 2,
    }


def _plan() -> dict:
    return {
        "days": [
            {
                "day": 1,
                "date": "2026-11-10",
                "items": [_stop("lhr_fort", "Fort")],
                "weather": {"hot": False, "rainy": False, "rain_pct": 0},
            },
            {
                "day": 2,
                "date": "2026-11-11",
                "items": [_stop("lhr_bazaar", "Bazaar")],
                "weather": {"hot": False, "rainy": False, "rain_pct": 0},
            },
        ]
    }


def test_parser_supports_change_types():
    assert parse_change("remove stop lhr_fort on day 1").kind == ChangeKind.REMOVE
    assert parse_change("start later by 90 minutes on day 2").minutes == 90


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [("14:30", "14:30"), ("2:30 pm", "14:30"), ("12:05 am", "00:05"), ("12:00 pm", "12:00"), ("23:59", "23:59")],
)
def test_parser_preserves_clock_minutes(phrase, expected):
    change = parse_change(f"current time is {phrase} on day 2")

    assert change.day == 2
    assert change.context["current_time"] == expected


@pytest.mark.parametrize("phrase", ["24:00", "25:70", "2:60 pm", "13:00 pm", "00:30 am"])
def test_parser_rejects_invalid_clock_times(phrase):
    with pytest.raises(ValueError, match="valid time"):
        parse_change(f"current time is {phrase}")


@pytest.mark.parametrize(("phrase", "minutes"), [("15 min", 15), ("30 minutes", 30), ("2 hrs", 120), ("2 hours", 120)])
def test_parser_handles_delay_units(phrase, minutes):
    change = parse_change(f"start later by {phrase} on day 2")

    assert change.day == 2
    assert change.minutes == minutes


def test_start_later_shifts_requested_day_without_mutating_original():
    plan = _plan()
    stop = plan["days"][1]["items"][0]
    stop.update(start="10:00", end="11:00")
    prefs = {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"}

    updated, diff = apply_change(plan, prefs, parse_change("start later by 30 minutes on day 2"), _catalog())

    assert diff.affected_days == [2]
    assert updated["days"][0] == plan["days"][0]
    assert updated["days"][1]["items"][0]["start"] == "10:30"
    assert updated["days"][1]["items"][0]["end"] == "11:30"
    assert stop["start"] == "10:00"


def test_start_later_cannot_shift_a_stop_past_closing_time():
    plan = _plan()
    plan["days"][0]["items"][0].update(start="17:00", end="18:00")
    prefs = {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"}

    with pytest.raises(ValueError, match="opening hours"):
        apply_change(plan, prefs, parse_change("start later by 15 minutes"), _catalog())


def test_start_later_preserves_visited_and_skipped_times():
    plan = _plan()
    day = plan["days"][0]
    day["items"][0].update(start="09:00", end="10:00")
    day["items"].extend(
        [
            {**_stop("skipped", "Skipped"), "start": "10:00", "end": "11:00"},
            {**_stop("next", "Next"), "start": "11:00", "end": "12:00"},
        ]
    )
    plan["execution"] = {"completed_stop_ids": ["lhr_fort"], "skipped_stop_ids": ["skipped"]}
    prefs = {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"}

    updated, _ = apply_change(plan, prefs, parse_change("start later by 30 minutes"), _catalog())

    assert updated["days"][0]["items"][:2] == day["items"][:2]
    assert updated["days"][0]["items"][2]["start"] == "11:30"
    assert updated["execution"] == plan["execution"]


@pytest.mark.parametrize("day", [-1, 0, 3, 32])
def test_invalid_day_does_not_change_itinerary(client, auth, day):
    itinerary = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{itinerary['id']}"
    response = client.post(
        f"{url}/replan",
        headers=auth,
        json={"request_text": f"start later by 30 minutes on day {day}"},
    )

    assert response.status_code == 400
    assert client.get(url, headers=auth).json()["plan"] == itinerary["plan"]


@pytest.mark.parametrize(
    ("method", "suffix", "payload"),
    [
        ("POST", "replan", {"request_text": "start later by 30 minutes"}),
        ("POST", "replan/preview", {"request_text": "start later by 30 minutes"}),
        ("POST", "replan/chat", {"request_text": "start later by 30 minutes"}),
        ("GET", "replan/history", None),
        ("GET", "progress", None),
        ("PUT", "progress", {"day": 1}),
        ("GET", "versions", None),
        ("POST", "versions/restore", {"version": 1}),
        ("GET", "weather-suggestions", None),
    ],
)
def test_every_replanning_route_requires_authentication_and_ownership(client, auth, method, suffix, payload):
    itinerary = _generated_itinerary(client, auth)
    endpoint = f"/api/v1/itineraries/{itinerary['id']}/{suffix}"
    request = {"json": payload} if payload is not None else {}
    assert client.request(method, endpoint, **request).status_code == 401

    registration = client.post(
        "/api/v1/auth/register",
        json={"name": "Other Traveler", "email": f"other-{itinerary['id']}@example.com", "password": "Secret@123"},
    )
    assert registration.status_code == 201
    other = {"Authorization": f"Bearer {registration.json()['token']}"}
    assert client.request(method, endpoint, headers=other, **request).status_code == 404


def test_invalid_second_edit_does_not_persist_first_edit(client, auth):
    itinerary = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{itinerary['id']}"
    stop = _first_stop(itinerary["plan"])
    response = client.post(
        f"{url}/replan",
        headers=auth,
        json={"request_text": f"remove {stop['id']}; then add nonexistent on day 2"},
    )

    assert response.status_code == 400
    assert client.get(url, headers=auth).json()["plan"] == itinerary["plan"]
    assert client.get(f"{url}/versions", headers=auth).json() == []
    assert client.get(f"{url}/replan/history", headers=auth).json() == []


def test_concurrent_replans_preserve_both_changes_and_create_unique_versions(client, auth):
    itinerary = _generated_itinerary(client, auth)
    itinerary_id = itinerary["id"]
    url = f"/api/v1/itineraries/{itinerary_id}"
    stops = [next(item["id"] for item in day["items"] if item["kind"] == "stop") for day in itinerary["plan"]["days"]]

    def remove_stop(stop_id):
        return client.post(f"{url}/replan", headers=auth, json={"request_text": f"remove {stop_id}"})

    with ThreadPoolExecutor(max_workers=2) as workers:
        with SessionLocal.begin() as blocker:
            blocker.get(Itinerary, itinerary_id, with_for_update=True)
            futures = [workers.submit(remove_stop, stop_id) for stop_id in stops]
            # Release the row only after both requests have reached the contested write or lock.
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    waiting = connection.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                        )
                    )
                    if waiting == 2:
                        break
                    time.sleep(0.025)
                else:
                    pytest.fail("Both replanning requests did not reach the contested row.")
        responses = [future.result(timeout=10) for future in futures]

    assert [response.status_code for response in responses] == [200, 200]
    assert {response.json()["version"] for response in responses} == {1, 2}
    plan = client.get(url, headers=auth).json()["plan"]
    assert not set(stops) & {item.get("id") for day in plan["days"] for item in day["items"]}
    assert len(client.get(f"{url}/replan/history", headers=auth).json()) == 2


def test_successive_replans_cannot_spend_the_same_remaining_budget(monkeypatch):
    itinerary = Itinerary(
        city_id="lahore",
        total_cost=6_000,
        days=2,
        preferences={"budget": 20_000},
        plan={**_plan(), "totals": {"total": 6_000}, "execution": {"remaining_budget": 5_000}},
    )
    prices = iter([9_000, 12_000])
    monkeypatch.setattr(replanning, "trip_totals", lambda *args: {"total": next(prices), "within": True})
    request = ReplanBody(request_text="There is rain on day 1")

    first_plan, _, _ = replanning._preview(itinerary, request, _catalog())

    assert itinerary.plan["execution"]["remaining_budget"] == 5_000
    assert first_plan["totals"]["left"] == 2_000
    assert first_plan["execution"]["remaining_budget"] == 2_000
    itinerary.plan = first_plan
    with pytest.raises(ValueError, match="only Rs 2,000 remains"):
        replanning._preview(itinerary, request, _catalog())


@pytest.mark.parametrize("rainy", [False, True])
def test_weather_suggestions_avoid_locked_stops_and_scheduled_replacements(client, auth, rainy):
    generated = _generated_itinerary(client, auth)
    with SessionLocal() as db:
        itinerary = db.get(Itinerary, generated["id"])
        cat = load_catalog(db)
        indoor = [poi for poi in cat.pois("lahore") if not poi["outdoor"]]
        assert len(indoor) >= 2
        itinerary.plan = {
            **itinerary.plan,
            "days": [
                {
                    "day": 1,
                    "weather": {"rainy": rainy},
                    "items": [
                        {**_stop("outdoor", "Outdoor"), "outdoor": True},
                        {**_stop("completed", "Completed"), "outdoor": True},
                        {**_stop("skipped", "Skipped"), "outdoor": True},
                    ],
                },
                {"day": 2, "weather": {"rainy": False}, "items": [{**indoor[0], "kind": "stop"}]},
            ],
            "execution": {"completed_stop_ids": ["completed"], "skipped_stop_ids": ["skipped"]},
        }
        db.commit()

    url = f"/api/v1/itineraries/{generated['id']}/weather-suggestions"
    response = client.get(url, headers=auth)

    assert response.status_code == 200
    suggestions = response.json()["suggestions"]
    if rainy:
        assert [suggestion["stop_id"] for suggestion in suggestions] == ["outdoor"]
        assert suggestions[0]["suggested_place_id"] == indoor[1]["id"]
    else:
        assert suggestions == []


@pytest.mark.parametrize("budget_scope", ["all", "places_food"])
def test_replan_second_city_preserves_intercity_travel_and_untouched_days(client, auth, catalog, budget_scope):
    generated = client.post(
        "/api/v1/itineraries/generate",
        headers=auth,
        json={
            "preferences": {
                "city": "lahore",
                "start_date": "2099-01-10",
                "days": 4,
                "budget": 400000,
                "group_type": "couple",
                "group_size": 2,
                "budget_scope": budget_scope,
                "multi": [{"city": "lahore", "days": 2}, {"city": "islamabad", "days": 2}],
            },
        },
    )
    assert generated.status_code == 200, generated.text
    itinerary = generated.json()["itineraries"][0]
    plan = itinerary["plan"]
    target_day = plan["days"][2]
    stop = next(item for item in target_day["items"] if item["kind"] == "stop")
    scheduled = {item["id"] for day in plan["days"] for item in day["items"] if item["kind"] == "stop"}
    replacement = next(poi for poi in catalog.pois("islamabad") if poi["id"] not in scheduled)
    url = f"/api/v1/itineraries/{itinerary['id']}"
    request = {"request_text": f"remove {stop['id']} on day 3; then add {replacement['id']} on day 3"}

    preview = client.post(f"{url}/replan/preview", headers=auth, json=request)

    assert preview.status_code == 200, preview.text
    result = preview.json()
    edited = result["plan"]
    assert result["diff"]["affected_days"] == [3]
    assert edited["days"][:2] == plan["days"][:2]
    assert edited["days"][3] == plan["days"][3]
    assert edited["days"][2]["items"][0] == target_day["items"][0]
    assert edited["days"][2]["items"][0]["kind"] == "travel"
    assert replacement["id"] in {item.get("id") for item in edited["days"][2]["items"]}
    assert stop["id"] not in {item.get("id") for item in edited["days"][2]["items"]}
    old, new = plan["totals"], edited["totals"]
    assert new["travel_to_city"] == old["travel_to_city"] > 0
    assert new["stay"] == old["stay"] and new["meals"] == old["meals"]
    assert new["per_day"][:2] == old["per_day"][:2]
    # Total, budget check and "left over" use the same lines; left-out travel is in none of them.
    travel_in = new["travel_to_city"] if budget_scope == "all" else 0
    assert new["total"] == travel_in + sum(row["total"] for row in new["per_day"])
    assert new["counted"] == new["total"] and new["left"] == new["budget"] - new["total"]
    applied = client.post(f"{url}/replan", headers=auth, json=request)
    assert applied.status_code == 200, applied.text
    assert client.get(url, headers=auth).json()["plan"] == applied.json()["plan"] == edited

    invalid = client.post(
        f"{url}/replan",
        headers=auth,
        json={"request_text": f"move {replacement['id']} on day 3 to day 1"},
    )
    assert invalid.status_code == 400 and "same city" in invalid.json()["detail"]
    assert client.get(url, headers=auth).json()["plan"] == edited


def test_remove_rebuilds_only_affected_day():
    plan = _plan()
    updated, diff = apply_change(
        plan,
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        ChangeRequest(kind=ChangeKind.REMOVE, place_id="lhr_fort", day=1),
        _catalog(),
    )
    assert diff.affected_days == [1]
    assert updated["days"][0]["items"] == []
    assert updated["days"][1] == plan["days"][1]


def test_reschedule_continues_from_current_location():
    plan = _plan()
    plan["days"][0]["items"] = [
        _stop("near_origin", "Near origin"),
        _stop("far_from_origin", "Far from origin"),
    ]
    plan["days"][0]["items"][0]["lat"] = 31.52
    plan["days"][0]["items"][0]["lon"] = 74.35
    plan["days"][0]["items"][1]["lat"] = 31.55
    plan["days"][0]["items"][1]["lon"] = 74.40
    execution = {
        "day": 1,
        "current_lat": 31.55,
        "current_lon": 74.40,
    }

    _reschedule(
        plan["days"][0],
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        _catalog(),
        execution,
    )

    stops = [item for item in plan["days"][0]["items"] if item.get("kind") == "stop"]
    assert [stop["id"] for stop in stops] == ["far_from_origin", "near_origin"]
    assert stops[0]["leg"]["km"] == 0
    assert "origin=31.550000,74.400000" in plan["days"][0]["route_url"]


def test_add_rebuilds_requested_day():
    updated, diff = apply_change(
        _plan(),
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        ChangeRequest(kind=ChangeKind.ADD, place_id="lhr_museum", day=1),
        _catalog(),
    )
    assert diff.added == ["Museum"]
    assert updated["days"][0]["items"][0]["id"] == "lhr_fort"
    assert updated["days"][0]["items"][1]["id"] == "lhr_museum"


def test_move_rebuilds_source_and_target_days():
    updated, diff = apply_change(
        _plan(),
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        ChangeRequest(kind=ChangeKind.MOVE, place_id="lhr_fort", day=1, target_day=2),
        _catalog(),
    )

    assert diff.affected_days == [1, 2]
    assert diff.moved == ["Fort"]
    assert updated["days"][0]["items"] == []
    assert [item["id"] for item in updated["days"][1]["items"]] == ["lhr_bazaar", "lhr_fort"]


def test_start_later_rejects_schedule_past_day_limit():
    plan = _plan()
    plan["days"][0]["items"][0].update({"start": "20:30", "end": "21:30"})

    with pytest.raises(ValueError, match="allowed end time"):
        apply_change(
            plan,
            {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
            ChangeRequest(kind=ChangeKind.START_LATER, day=1, minutes=60),
            _catalog(),
        )


def test_add_rejects_duplicate_and_unknown_places():
    plan = _plan()
    prefs = {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"}
    catalog = _catalog()
    catalog.pois_by_city["lahore"].append(_stop("lhr_fort", "Fort"))

    with pytest.raises(ValueError, match="already in the itinerary"):
        apply_change(
            plan,
            prefs,
            ChangeRequest(kind=ChangeKind.ADD, place_id="lhr_fort", day=1),
            catalog,
        )

    with pytest.raises(ValueError, match="not available"):
        apply_change(
            plan,
            prefs,
            ChangeRequest(kind=ChangeKind.ADD, place_id="unknown", day=1),
            catalog,
        )


def test_parser_rejects_unsupported_request():
    with pytest.raises(ValueError, match="couldn.t identify"):
        parse_change("make the trip more relaxing")


@pytest.mark.parametrize(
    "wording",
    [
        "Remove the Lahore Fort on day 2",
        "Could you drop Lahore Fort from day 2?",
        "Please take Lahore Fort off day 2",
        "Can we leave out Lahore Fort on the second day?",
        "I'd rather not visit Lahore Fort on day 2",
        "We don't want to visit Lahore Fort on day 2",
    ],
)
def test_remove_paraphrases_keep_the_entire_stop_name(wording):
    change = parse_change(wording)
    assert (change.kind, change.place_id, change.day) == (ChangeKind.REMOVE, "lahore fort", 2)


def test_remove_day_requests_clarify_the_effect():
    named_day = parse_change("remove day 2")
    assert (named_day.kind, named_day.day) == (ChangeKind.SHORTEN_TRIP, 2)
    shorter = parse_change("Shorten the trip to one day")
    assert (shorter.kind, shorter.days_to_keep) == (ChangeKind.SHORTEN_TRIP, 1)


def test_negated_removal_does_not_remove_a_stop():
    with pytest.raises(ValueError, match="keep those stops"):
        parse_change("Please don't remove Lahore Fort on day 2")


def test_remove_the_place_resolves_only_one_upcoming_stop():
    plan = _plan()
    prefs = {"city": "lahore", "city_id": "lahore"}
    request = parse_change("remove the place on day 2")

    result, diff = apply_change(plan, prefs, request, _catalog())
    assert diff.removed == ["Bazaar"]
    assert result["days"][1]["items"] == []

    plan["days"][1]["items"].append(_stop("lhr_fort_2", "Lahore Fort"))
    with pytest.raises(ReplanClarification, match="Which stop on Day 2") as clarification:
        apply_change(plan, prefs, request, _catalog())
    assert [choice.label for choice in clarification.value.choices] == ["Bazaar (Day 2)", "Lahore Fort (Day 2)"]


def test_ambiguous_name_offers_only_editable_matches(client, auth):
    itinerary = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{itinerary['id']}"
    with SessionLocal.begin() as db:
        row = db.get(Itinerary, itinerary["id"])
        plan = row.plan.copy()
        day = plan["days"][1]
        stops = [item for item in day["items"] if item["kind"] == "stop"]
        assert len(stops) >= 2
        stops[0]["name"], stops[1]["name"] = "Old Gate", "New Gate"
        for index, stop in enumerate(stops[2:], 1):
            stop["name"] = f"Other Sight {index}"
        plan["execution"] = {"completed_stop_ids": [stops[0]["id"]]}
        row.plan = plan

    preview = client.post(f"{url}/replan/preview", headers=auth, json={"request_text": "remove Gate on day 2"})

    assert preview.status_code == 400
    choices = preview.json()["detail"]["choices"]
    assert [choice["label"] for choice in choices] == ["New Gate (Day 2)"]
    assert choices[0]["changes"][0]["place_id"] == stops[1]["id"]


def test_selecting_clarification_keeps_other_edits_and_requires_confirmation(client, auth):
    itinerary = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{itinerary['id']}"
    before = itinerary["plan"]
    stops = [item for item in before["days"][1]["items"] if item["kind"] == "stop"]
    assert len(stops) > 1
    request = {"request_text": "I have Rs 250,000 left; then remove the place on day 2"}

    clarification = client.post(f"{url}/replan/preview", headers=auth, json=request)

    assert clarification.status_code == 400
    detail = clarification.json()["detail"]
    assert detail["message"] == "Which stop on Day 2 should I remove?"
    assert [choice["label"] for choice in detail["choices"]] == [f"{stop['name']} (Day 2)" for stop in stops]
    changes = detail["choices"][0]["changes"]
    assert [change["kind"] for change in changes] == ["update_budget", "remove"]
    assert changes[1]["place_id"] == stops[0]["id"]
    assert client.get(url, headers=auth).json()["plan"] == before

    preview_request = {**request, "changes": changes}
    preview = client.post(f"{url}/replan/preview", headers=auth, json=preview_request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["diff"]["removed"] == [stops[0]["name"]]
    assert preview.json()["diff"]["budget_amount"] == 250000
    assert client.get(url, headers=auth).json()["plan"] == before

    applied = client.post(f"{url}/replan", headers=auth, json=preview_request)
    assert applied.status_code == 200, applied.text
    assert applied.json()["plan"] == preview.json()["plan"]


def test_clear_stops_keeps_trip_days_and_completed_stops():
    plan = _plan()
    completed = {**_stop("visited", "Visited stop"), "start": "09:00", "end": "10:00"}
    plan["days"][1]["items"].append(completed)
    plan["execution"] = {"completed_stop_ids": ["visited"]}
    prefs = {"city": "lahore", "city_id": "lahore"}

    result, diff = apply_change(plan, prefs, parse_change("clear stops on day 2"), _catalog())

    assert diff.removed == ["Bazaar"]
    assert diff.cleared_days == [2]
    assert result["days"][0] == plan["days"][0]
    assert [stop["id"] for stop in result["days"][1]["items"]] == ["visited"]


def test_exact_stop_name_beats_a_partial_match():
    plan = _plan()
    plan["days"][0]["items"] = [_stop("lhr_lahore", "Lahore Fort"), _stop("lhr_regional", "Fort")]
    prefs = {"city": "lahore", "city_id": "lahore", "size": 1}
    result, diff = apply_change(plan, prefs, parse_change("remove Fort on day 1"), _catalog())
    assert diff.removed == ["Fort"]
    assert [stop["id"] for stop in result["days"][0]["items"]] == ["lhr_lahore"]


@pytest.mark.parametrize("valid_place", [True, False])
def test_semantic_preview_resolves_catalog_ids_and_applies_the_confirmed_change(client, auth, valid_place):
    itinerary = _generated_itinerary(client, auth)
    stop = _first_stop(itinerary["plan"])
    change = {"kind": "remove", "place_id": stop["id"] if valid_place else "invented_id", "day": 1}
    model = FakeLLM(text=json.dumps({"changes": [change]}))
    app.dependency_overrides[llm] = lambda: model
    endpoint = f"/api/v1/itineraries/{itinerary['id']}/replan"
    body = {"request_text": f"{stop['name']} can come off the agenda."}

    preview = client.post(f"{endpoint}/preview", headers=auth, json=body)

    assert len(model.calls) == 1
    assert client.get(f"{endpoint}/history", headers=auth).json() == []
    if not valid_place:
        assert preview.status_code == 400
        return
    assert preview.status_code == 200, preview.text
    assert preview.json()["diff"]["removed"] == [stop["name"]]
    applied = client.post(endpoint, headers=auth, json={**body, "changes": preview.json()["resolved_changes"]})
    assert applied.status_code == 200, applied.text
    assert applied.json()["plan"] == preview.json()["plan"]
    assert len(model.calls) == 1


def test_parser_accepts_natural_aliases_and_multiple_changes():
    changes = parse_changes("remove the fort on day 1 and start later by 30 mins on day 1")

    assert [change.kind for change in changes] == [ChangeKind.REMOVE, ChangeKind.START_LATER]
    assert changes[0].place_id == "fort"
    assert changes[1].minutes == 30


def test_change_start_location_to_city_updates_trip_departure_not_stop_day(catalog):
    changes = itinerary_changes("change start location to Murree", catalog)

    assert len(changes) == 1
    assert changes[0].kind == ChangeKind.TRIP_SETTINGS
    assert changes[0].trip.departure_city == "murree"


@pytest.mark.parametrize("text", ["add one more place", "add another stop on day 2", "find any attraction"])
def test_generic_place_requests_use_selected_or_stated_day_and_catalog(catalog, text):
    change = parse_changes(text, selected_day=2)[0]

    assert change.kind == ChangeKind.ADD
    assert change.day == 2
    assert change.place_id == "any"


def test_generic_add_selects_an_unused_catalog_place_that_fits_the_day():
    plan = _plan()
    prefs = {"city": "lahore", "city_id": "lahore", "size": 1, "days": 2, "day_start": "09:00"}

    revised, diff = apply_change(plan, prefs, parse_changes("add one more place")[0], _catalog())

    assert diff.added == ["Museum"]
    assert [item["name"] for item in revised["days"][0]["items"] if item["kind"] == "stop"] == ["Fort", "Museum"]


def test_parser_marks_multiple_visited_stops():
    changes = parse_changes("I've already visited the first two places")

    assert [change.kind for change in changes] == [ChangeKind.MARK_VISITED, ChangeKind.MARK_VISITED]
    assert [change.place_id for change in changes] == ["first", "second"]


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("I only have Rs 20,000 left", 20_000),
        ("Reduce the remaining budget to 25k", 25_000),
        ("I have 1.5 lakh left for the trip", 150_000),
    ],
)
def test_parser_accepts_budget_updates(text, amount):
    change = parse_change(text)

    assert change.kind == ChangeKind.UPDATE_BUDGET
    assert change.budget_amount == amount


def test_budget_update_is_persisted_in_execution_state():
    updated, diff = apply_changes(
        _plan(),
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        parse_changes("I only have Rs 20,000 left"),
        _catalog(),
    )

    assert diff.budget_amount == 20_000
    assert updated["execution"]["remaining_budget"] == 20_000


def test_budget_update_is_reflected_in_plan_totals(client, auth):
    itinerary = _generated_itinerary(client, auth)

    response = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/replan",
        headers=auth,
        json={"request_text": "I have Rs 20,000 left"},
    )

    assert response.status_code == 200, response.text
    totals = response.json()["plan"]["totals"]
    assert totals["budget"] == 20_000
    assert totals["remaining_budget"] == 20_000


def test_parser_extracts_combined_trip_context():
    change = parse_change("It is raining, I am tired, keep me somewhere nearby and avoid stairs on day 1")

    assert change.kind == ChangeKind.UPDATE_CONTEXT
    assert change.day == 1
    assert change.context == {
        "weather": "rainy",
        "fatigue": "high",
        "accessibility": "step_free",
        "max_distance_km": 3.0,
    }


def test_parser_keeps_context_with_a_place_request():
    change = parse_change("Find a nearby indoor place on day 2")

    assert change.kind == ChangeKind.ADD
    assert change.place_id == "indoor"
    assert change.day == 2
    assert change.context["max_distance_km"] == 3.0


def test_context_update_persists_and_changes_weather():
    updated, diff = apply_changes(
        _plan(),
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        parse_changes("It is raining on day 1"),
        _catalog(),
    )

    assert diff.context["weather"] == "rainy"
    assert updated["execution"]["context"]["weather"] == "rainy"
    assert updated["days"][0]["weather"]["rainy"] is True


def test_mark_visited_keeps_stop_and_locks_it():
    updated, diff = apply_changes(
        _plan(),
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        parse_changes("I've already visited the first place"),
        _catalog(),
    )

    assert diff.visited == ["Fort"]
    assert updated["execution"]["completed_stop_ids"] == ["lhr_fort"]
    assert updated["days"][0]["items"][0]["id"] == "lhr_fort"


def test_multiple_changes_can_use_a_catalog_topic():
    updated, diff = apply_changes(
        _plan(),
        {"city": "lahore", "city_id": "lahore", "size": 2, "day_start": "09:00"},
        parse_changes("remove the fort on day 1; add a cultural place on day 2"),
        _catalog(),
    )

    assert diff.removed == ["Fort"]
    assert diff.added == ["Museum"]
    assert updated["days"][0]["items"] == []
    assert updated["days"][1]["items"][0]["id"] == "lhr_bazaar"


def test_preview_does_not_persist_and_apply_creates_version(client, auth):
    itinerary = _generated_itinerary(client, auth)
    stop = _first_stop(itinerary["plan"])
    request = {"request_text": f"remove stop {stop['id']} on day 1"}

    preview = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/replan/preview",
        headers=auth,
        json=request,
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["version"] == 0
    assert preview.json()["diff"]["removed"] == [stop["name"]]

    unchanged = client.get(f"/api/v1/itineraries/{itinerary['id']}", headers=auth)
    assert unchanged.status_code == 200
    assert _first_stop(unchanged.json()["plan"])["id"] == stop["id"]

    applied = client.post(f"/api/v1/itineraries/{itinerary['id']}/replan", headers=auth, json=request)
    assert applied.status_code == 200, applied.text
    assert applied.json()["version"] == 1
    assert all(item.get("id") != stop["id"] for day in applied.json()["plan"]["days"] for item in day["items"])

    versions = client.get(f"/api/v1/itineraries/{itinerary['id']}/versions", headers=auth)
    assert versions.status_code == 200
    assert [version["version"] for version in versions.json()] == [1]
    snapshot = versions.json()[0]["plan"]
    assert snapshot["days"] == itinerary["plan"]["days"]
    assert snapshot["totals"] == itinerary["plan"]["totals"]
    assert "trip_preferences" in snapshot


def test_restore_creates_new_version_with_previous_plan(client, auth):
    itinerary = _generated_itinerary(client, auth)
    stop = _first_stop(itinerary["plan"])
    replan = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/replan",
        headers=auth,
        json={"request_text": f"remove stop {stop['id']} on day 1"},
    )
    assert replan.status_code == 200, replan.text
    assert replan.json()["version"] == 1

    restored = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/versions/restore",
        headers=auth,
        json={"version": 1},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == 2
    assert _first_stop(restored.json()["plan"])["id"] == stop["id"]

    versions = client.get(f"/api/v1/itineraries/{itinerary['id']}/versions", headers=auth)
    assert [version["version"] for version in versions.json()] == [2, 1]


def test_replan_rejects_budget_overflow(client, auth):
    itinerary = _generated_itinerary(client, auth)
    with SessionLocal() as db:
        stored = db.get(Itinerary, itinerary["id"])
        preferences = dict(stored.preferences)
        preferences["budget"] = 1
        stored.preferences = preferences
        db.commit()
        available = load_catalog(db).pois("lahore")
    planned_ids = {
        item["id"] for day in itinerary["plan"]["days"] for item in day["items"] if item.get("kind") == "stop"
    }
    new_place = next(place for place in available if place["id"] not in planned_ids)
    response = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/replan",
        headers=auth,
        json={"request_text": f"add place {new_place['id']} on day 1"},
    )

    assert response.status_code == 400
    assert "budget" in response.json()["detail"].lower()


def test_progress_rejects_unknown_stops_and_locks_completed_stops(client, auth):
    itinerary = _generated_itinerary(client, auth)
    stop = _first_stop(itinerary["plan"])
    progress_url = f"/api/v1/itineraries/{itinerary['id']}/progress"

    unknown = client.put(
        progress_url,
        headers=auth,
        json={"day": 1, "completed_stop_ids": ["does-not-exist"]},
    )
    assert unknown.status_code == 400
    assert "Unknown stop" in unknown.json()["detail"]

    updated = client.put(
        progress_url,
        headers=auth,
        json={
            "day": 1,
            "completed_stop_ids": [stop["id"]],
            "current_time": "14:00",
            "current_lat": 31.5204,
            "current_lon": 74.3587,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["completed_stop_ids"] == [stop["id"]]
    assert updated.json()["current_lat"] == 31.5204
    assert updated.json()["current_lon"] == 74.3587

    blocked = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/replan",
        headers=auth,
        json={"request_text": f"remove stop {stop['id']} on day 1"},
    )
    assert blocked.status_code == 400
    assert "already completed" in blocked.json()["detail"]


def test_replanning_is_owner_scoped(client, auth):
    itinerary = _generated_itinerary(client, auth)
    other = client.post(
        "/api/v1/auth/register",
        json={"name": "Other User", "email": "replan-other@example.com", "password": "Secret@123"},
    )
    assert other.status_code == 201
    other_auth = {"Authorization": f"Bearer {other.json()['token']}"}

    response = client.get(f"/api/v1/itineraries/{itinerary['id']}/versions", headers=other_auth)
    assert response.status_code == 404

    response = client.post(
        f"/api/v1/itineraries/{itinerary['id']}/replan/preview",
        headers=other_auth,
        json={"request_text": "start later by 30 minutes on day 1"},
    )
    assert response.status_code == 404


def test_lighter_day_chat_uses_typed_follow_ups_without_writing_until_apply(client, auth, monkeypatch):
    itinerary = _generated_itinerary(client, auth)
    itinerary_id = itinerary["id"]
    url = f"/api/v1/itineraries/{itinerary_id}/replan"
    stops = [
        {"id": "locked_gate", "name": "Old Gate"},
        {"id": "museum", "name": "Lahore Museum"},
        {"id": "fort", "name": "Lahore Fort"},
    ]
    monkeypatch.setitem(app.dependency_overrides, llm, lambda: FakeLLM())
    with SessionLocal() as db:
        row = db.get(Itinerary, itinerary_id)
        plan = copy.deepcopy(row.plan)
        scheduled = [item for item in plan["days"][1]["items"] if item["kind"] == "stop"]
        assert len(scheduled) >= len(stops)
        plan["days"][1]["items"] = [{**item, **stop} for item, stop in zip(scheduled[: len(stops)], stops, strict=True)]
        plan["execution"] = {"completed_stop_ids": ["locked_gate"]}
        row.plan = {**plan}
        db.commit()

    first = client.post(f"{url}/chat", headers=auth, json={"request_text": "I'd rather do fewer stops tomorrow"})
    assert first.status_code == 200, first.text
    assert first.json()["lighter_day"] == {"day": None}
    assert first.json()["preview"] is None

    second = client.post(
        f"{url}/chat", headers=auth, json={"request_text": "The second day", "lighter_day": first.json()["lighter_day"]}
    )
    assert second.status_code == 200, second.text
    payload = second.json()
    preview = payload["preview"]
    assert preview["diff"]["affected_days"] == [2]
    assert len(preview["diff"]["removed"]) == 1
    assert client.get(f"{url}/history", headers=auth).json() == []

    removed = preview["diff"]["removed"][0]
    revision = client.post(
        f"{url}/chat",
        headers=auth,
        json={"request_text": f"Keep {removed} after all", "draft": preview["resolved_changes"]},
    )
    assert revision.status_code == 200, revision.text
    assert revision.json()["preview"] is None
    assert client.get(f"{url}/history", headers=auth).json() == []
    updated = client.post(
        url, headers=auth, json={"request_text": "The second day", "changes": preview["resolved_changes"]}
    )
    assert updated.status_code == 200, updated.text
    items = updated.json()["plan"]["days"][1]["items"]
    assert "locked_gate" in {item["id"] for item in items if item["kind"] == "stop"}


@pytest.mark.parametrize("valid_place", [True, False])
def test_replan_chat_grounds_model_follow_ups(client, auth, monkeypatch, valid_place):
    itinerary = _generated_itinerary(client, auth)
    stop = _first_stop(itinerary["plan"])
    model = FakeLLM(
        json_answer={"changes": [{"kind": "remove", "day": 1, "place_id": stop["id"] if valid_place else "invented"}]}
    )
    monkeypatch.setitem(app.dependency_overrides, llm, lambda: model)
    url = f"/api/v1/itineraries/{itinerary['id']}/replan"
    response = client.post(
        f"{url}/chat",
        headers=auth,
        json={
            "request_text": "Yes, the second option",
            "messages": [{"role": "assistant", "text": "Would you prefer to move the stop or take it off the plan?"}],
        },
    )
    assert response.status_code == 200, response.text
    assert "second option" in model.prompts[0][1]
    assert "Would you prefer" in model.prompts[0][1]
    if valid_place:
        assert response.json()["preview"]["diff"]["removed"] == [stop["name"]]
    else:
        assert response.json()["preview"] is None
        assert response.json()["message"]
    assert client.get(f"{url}/history", headers=auth).json() == []


def test_shorten_trip_preview_apply_and_restore_update_day_counts(client, auth):
    trip = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{trip['id']}"
    body = {"request_text": "Remove day 2"}
    preview = client.post(f"{url}/replan/preview", headers=auth, json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["diff"]["removed_days"] == [2]
    assert [d["day"] for d in preview.json()["plan"]["days"]] == [1]
    assert client.get(url, headers=auth).json()["days"] == 2

    applied = client.post(url + "/replan", headers=auth, json={**body, "changes": preview.json()["resolved_changes"]})
    assert applied.status_code == 200, applied.text
    saved = client.get(url, headers=auth).json()
    assert saved["days"] == saved["preferences"]["days"] == 1
    assert len(saved["plan"]["totals"]["per_day"]) == 1
    assert saved["plan"]["totals"]["stay"] == 0

    restored = client.post(url + "/versions/restore", headers=auth, json={"version": 1})
    assert restored.status_code == 200, restored.text
    saved = client.get(url, headers=auth).json()
    assert saved["days"] == saved["preferences"]["days"] == 2


def test_shorten_trip_preserves_days_with_progress(client, auth):
    trip = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{trip['id']}"
    stop = _first_stop({"days": [trip["plan"]["days"][1]]})
    progress = client.put(url + "/progress", headers=auth, json={"day": 2, "completed_stop_ids": [stop["id"]]})
    assert progress.status_code == 200, progress.text
    preview = client.post(url + "/replan/preview", headers=auth, json={"request_text": "Remove day 2"})
    assert preview.status_code == 400
    assert "recorded progress" in preview.json()["detail"]
    assert client.get(url, headers=auth).json()["days"] == 2


def test_share_location_reroutes_and_saves_only_the_selected_day(client, auth):
    trip = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{trip['id']}"
    with SessionLocal.begin() as db:
        itinerary = db.get(Itinerary, trip["id"])
        plan = copy.deepcopy(itinerary.plan)
        day = plan["days"][1]
        day["items"] = [item for item in day["items"] if item.get("type") != "dinner"]
        last = [item for item in day["items"] if item["kind"] == "stop"][-1]
        day["items"].append(
            {
                "kind": "break",
                "type": "dinner",
                "title": "Dinner at Test restaurant",
                "start": last["end"],
                "end": last["end"],
                "place": {"name": "Test restaurant", "meal_pp": 500},
            }
        )
        itinerary.plan = plan
    body = {"day": 2, "reroute": True, "current_lat": 31.52, "current_lon": 74.36, "current_time": "23:45"}
    response = client.put(url + "/progress", headers=auth, json=body)
    assert response.status_code == 200, response.text
    days = response.json()["plan"]["days"]
    assert days[0] == trip["plan"]["days"][0]
    assert days[1]["items"][0]["title"] == "Your location"
    assert "origin=31.520000,74.360000" in days[1]["route_url"]
    assert days[1]["directions"].startswith("Start at Your location")
    bare = {"items": [item for item in days[1]["items"] if item.get("type") not in ("dinner",) or "place" not in item]}
    meals = [item for item in days[1]["items"] if (item.get("place") or {}).get("name") == "Test restaurant"]
    if after_last_meal(bare) or meals:  # kept as dinner in the evening, or lunch around midday
        assert len(meals) == 1 and meals[0]["meal_cost"] == 500
    else:  # the rebuilt day ends in the morning: no dinner at 10:30
        assert not any(item.get("type") == "dinner" for item in days[1]["items"])
    assert client.get(url, headers=auth).json()["plan"]["days"] == days

    outside = client.put(url + "/progress", headers=auth, json={**body, "current_lat": 24.86, "current_lon": 67.01})
    assert outside.status_code == 400
    assert client.get(url, headers=auth).json()["plan"]["days"] == days

    shortened = client.post(url + "/replan", headers=auth, json={"request_text": "Remove day 2"})
    assert shortened.status_code == 200, shortened.text
    assert "current_lat" not in shortened.json()["plan"]["execution"]


def test_new_trip_starts_from_shared_location_even_with_a_hotel(client, auth):
    response = client.post(
        "/api/v1/itineraries/generate",
        headers=auth,
        json={
            "preferences": {
                "city": "lahore",
                "start_date": "2099-01-10",
                "days": 2,
                "budget": 500000,
                "group_type": "solo",
                "group_size": 1,
                "interests": ["history"],
                "current_lat": 31.52,
                "current_lon": 74.36,
                "stay_name": "My hotel",
                "stay_lat": 31.50,
                "stay_lon": 74.33,
            }
        },
    )
    assert response.status_code == 200, response.text
    day1, day2 = response.json()["itineraries"][0]["plan"]["days"]
    assert day1["items"][0]["title"] == "Your location"
    assert "origin=31.520000,74.360000" in day1["route_url"]
    assert day2["items"][0]["title"] == "My hotel"


@pytest.mark.parametrize(
    ("request_text", "kind"),
    [
        ("Could we give {place} a miss?", "remove"),
        ("take {place} out, please!", "remove"),
        ("I would rather not visit {place}", "remove"),
        ("scratch {place} on the first day", "remove"),
        ("I only have time for one day", "shorten_trip"),
        ("Let's wrap up after day one.", "shorten_trip"),
        ("We already visited {place}", "mark_visited"),
        ("I skipped {place}", "mark_skipped"),
        ("Can we push back the morning by half an hour?", "start_later"),
        ("For day 2, I have PKR 7.5k left", "update_budget"),
        ("There's just PKR 7,500 in my wallet to cover the rest.", "update_budget"),
        ("We need to be heading home after the first day.", "shorten_trip"),
    ],
)
def test_replan_chat_understands_free_text(client, auth, request_text, kind):
    trip = _generated_itinerary(client, auth)
    stop = _first_stop(trip["plan"])
    root = f"/api/v1/itineraries/{trip['id']}"
    message = request_text.format(place=stop["name"].swapcase())
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": message, "selected_day": 1})
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    assert preview is not None, response.text
    assert preview["resolved_changes"][0]["kind"] == kind
    if kind == "update_budget":
        assert preview["diff"]["budget_amount"] == 7500
    if kind == "remove":
        assert preview["diff"]["removed"] == [stop["name"]]
    assert client.get(root + "/replan/history", headers=auth).json() == []


@pytest.mark.parametrize("shorten", [False, True])
def test_cost_cutting_replan_allowed_on_already_overbudget_trip(client, auth, shorten):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    with SessionLocal() as db:
        row = db.get(Itinerary, trip["id"])
        row.preferences = {**row.preferences, "budget": 1}
        db.commit()
    stop = _first_stop(trip["plan"])
    text = "I only have one day" if shorten else f"Scratch {stop['name']}"
    preview = client.post(root + "/replan/chat", headers=auth, json={"request_text": text})
    assert preview.status_code == 200, preview.text
    proposed = preview.json()["preview"]
    assert proposed["diff"]["cost_after"] <= proposed["diff"]["cost_before"]
    assert not proposed["plan"]["totals"]["within"]
    applied = client.post(
        root + "/replan", headers=auth, json={"request_text": text, "changes": proposed["resolved_changes"]}
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["plan"] == proposed["plan"]
    assert client.get(root, headers=auth).json()["days"] == (1 if shorten else 2)


def test_typo_targets_canonical_stop_instead_of_requesting_exact_spelling(client, auth):
    trip = _generated_itinerary(client, auth)
    stop = _first_stop(trip["plan"])
    typo = stop["name"].swapcase().replace(" ", "-")[:-1]
    root = f"/api/v1/itineraries/{trip['id']}"
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": f"Take out {typo}."})
    assert response.status_code == 200, response.text
    assert response.json()["preview"]["diff"]["removed"] == [stop["name"]]


def test_remove_middle_day_keeps_later_stops_and_renumbers_dates(client, auth):
    trip = _generated_itinerary(client, auth, days=3)
    root = f"/api/v1/itineraries/{trip['id']}"
    original = trip["plan"]["days"]
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "Cross out the second day"})
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    assert preview["diff"]["removed_days"] == [2]
    assert [day["date"] for day in preview["plan"]["days"]] == [day["date"] for day in original[:2]]
    next_last = preview["plan"]["days"][-1]

    def ids(row):
        return [item["id"] for item in row["items"] if item["kind"] == "stop"]

    assert ids(next_last) == ids(original[2])


def test_chat_location_uses_selected_day_and_preserves_progress_on_reroute(client, auth):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    stop = _first_stop(trip["plan"])
    saved = client.put(root + "/progress", headers=auth, json={"day": 1, "skipped_stop_ids": [stop["id"]]})
    assert saved.status_code == 200, saved.text
    prompt = client.post(
        root + "/replan/chat",
        headers=auth,
        json={"request_text": "Start from where I am", "selected_day": 2},
    )
    assert prompt.json()["share_location_day"] == 2
    updated = client.put(
        root + "/progress",
        headers=auth,
        json={
            "day": 2,
            "current_lat": 31.52,
            "current_lon": 74.36,
            "reroute": True,
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["skipped_stop_ids"] == [stop["id"]]
    assert "origin=31.520000,74.360000" in updated.json()["plan"]["days"][1]["route_url"]


def test_intercity_departure_uses_coordinates_and_keeps_return_on_shortening(client, auth):
    trip = _generated_itinerary(client, auth, home_city="islamabad", current_lat=33.70, current_lon=73.04)
    root = f"/api/v1/itineraries/{trip['id']}"
    day = trip["plan"]["days"][0]
    assert day["items"][0]["title"] == "Your location to Lahore"
    assert "origin=33.700000,73.040000" in day["route_url"]
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "Let's make it a one-day trip"})
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    assert preview["plan"]["days"][0]["items"][-1]["title"] == "Lahore to Islamabad"


def test_move_statement_keeps_target_day_distinct_from_source_day():
    change = parse_change("Can you move Lahore Museum to day two?")
    assert change.kind == ChangeKind.MOVE
    assert change.day is None
    assert change.target_day == 2
    assert change.place_id == "lahore museum"


def test_rain_replacement_from_free_text_previews_both_sides(client, auth):
    trip = _generated_itinerary(client, auth)
    day = next(day for day in trip["plan"]["days"] if any(item.get("outdoor") for item in day["items"]))
    outside = next(item for item in day["items"] if item.get("outdoor"))
    root = f"/api/v1/itineraries/{trip['id']}"
    response = client.post(
        root + "/replan/chat",
        headers=auth,
        json={
            "request_text": f"With the rain, could we swap {outside['name']} for somewhere indoor?",
            "selected_day": day["day"],
        },
    )
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    assert preview["diff"]["removed"] == [outside["name"]]
    assert len(preview["diff"]["added"]) == 1
    new = next(
        item
        for item in preview["plan"]["days"][day["day"] - 1]["items"]
        if item.get("name") == preview["diff"]["added"][0]
    )
    assert not new["outdoor"]
    assert client.get(root + "/replan/history", headers=auth).json() == []


def test_remaining_budget_in_words_is_a_budget_edit_only():
    changes = parse_changes("All I have to spend now is twelve-thousand rupees.")
    assert len(changes) == 1
    assert changes[0].kind == ChangeKind.UPDATE_BUDGET
    assert changes[0].budget_amount == 12000
    assert parse_change("I have twenty-three thousand and one hundred left").budget_amount == 23100
    with pytest.raises(ValueError):
        parse_change("I have minus PKR -500 left.")


def test_model_remove_recovers_a_uniquely_named_stop_when_the_model_omits_the_id(client, auth, monkeypatch):
    trip = _generated_itinerary(client, auth)
    stop = _first_stop(trip["plan"])
    model = FakeLLM(
        json_answer={
            "changes": [{"kind": "remove", "target_day": 1, "minutes": 0, "budget_amount": 0}],
        }
    )
    monkeypatch.setitem(app.dependency_overrides, llm, lambda: model)
    root = f"/api/v1/itineraries/{trip['id']}"
    response = client.post(
        root + "/replan/chat",
        headers=auth,
        json={
            "request_text": f"We'd be happy if {stop['name']} came off the agenda.",
            "selected_day": 1,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["preview"]["diff"]["removed"] == [stop["name"]]
    assert client.get(root + "/replan/history", headers=auth).json() == []


def test_clock_time_delay_uses_the_actual_first_scheduled_item():
    plan = _plan()
    plan["days"][1]["items"][0].update(start="09:30", end="10:30")
    prefs = {"city": "lahore", "city_id": "lahore", "size": 2}
    request = parse_change("Could we start day two at 11 am?")
    assert request.start_time == "11:00"
    updated, _ = apply_change(plan, prefs, request, _catalog())
    assert updated["days"][1]["items"][0]["start"] == "11:00"
    assert updated["days"][1]["items"][0]["end"] == "12:00"


def test_only_places_budget_survives_a_replan(client, auth):
    trip = _generated_itinerary(client, auth, include_food=False)
    root = f"/api/v1/itineraries/{trip['id']}"
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "I can only stay one day"})
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    totals = preview["plan"]["totals"]
    assert totals["meals"] == totals["not_included"]["meals"] > 0
    assert all(row["meals"] == 0 for row in totals["per_day"])
    assert sum(row["total"] for row in totals["per_day"]) == totals["total"]
    assert preview["plan"]["days"][0]["food"] == []


def test_multi_city_shortening_updates_the_excluded_meal_estimate(client, auth):
    trip = _generated_itinerary(
        client,
        auth,
        days=4,
        include_food=False,
        include_travel=False,
        multi=[{"city": "lahore", "days": 2}, {"city": "islamabad", "days": 2}],
    )
    root = f"/api/v1/itineraries/{trip['id']}"
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "Remove the last day"})
    assert response.status_code == 200, response.text
    preview = response.json()["preview"]
    totals = preview["plan"]["totals"]
    assert totals["meals"] == totals["not_included"]["meals"] > 0
    assert totals["meals"] < trip["plan"]["totals"]["meals"]
    assert all(row["meals"] == 0 for row in totals["per_day"])
    assert sum(row["total"] for row in totals["per_day"]) == totals["total"]


def _chat_preview(client, auth, root, text):
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": text})
    assert response.status_code == 200, response.text
    assert response.json()["preview"], response.text
    return response.json()["preview"]


def _apply_preview(client, auth, root, text, preview):
    return client.post(
        root + "/replan",
        headers=auth,
        json={
            "request_text": text,
            "changes": preview["resolved_changes"],
            "preview_token": preview["preview_token"],
        },
    )


def test_extension_preserves_existing_stops_and_adds_an_affordable_linked_day(client, auth):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    text = "Add another day"
    preview = _chat_preview(client, auth, root, text)
    assert preview["diff"]["added_days"] == [3]
    assert preview["plan"]["days"][:2] == trip["plan"]["days"]
    assert preview["plan"]["days"][2]["linked_origin"]
    assert client.get(root, headers=auth).json()["days"] == 2
    response = _apply_preview(client, auth, root, text, preview)
    assert response.status_code == 200, response.text
    saved = client.get(root, headers=auth).json()
    assert saved["days"] == saved["preferences"]["days"] == 3
    assert saved["plan"]["totals"]["total"] <= saved["preferences"]["budget"]


def test_group_size_budget_and_restore_update_the_saved_settings(client, auth):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    text = "We are now 5 people and increase the budget by Rs 10,000"
    preview = _chat_preview(client, auth, root, text)
    assert preview["plan"]["trip_preferences"]["group_size"] == 5
    assert preview["diff"]["trip_budget"] == 510000
    reply = _apply_preview(client, auth, root, text, preview)
    assert reply.status_code == 200, reply.text
    saved = client.get(root, headers=auth).json()
    assert saved["preferences"]["group_size"] == 5 and saved["preferences"]["budget"] == 510000
    restored = client.post(root + "/versions/restore", headers=auth, json={"version": 1})
    assert restored.status_code == 200, restored.text
    assert client.get(root, headers=auth).json()["preferences"]["group_size"] == 1


def test_conversational_group_count_and_total_budget_without_a_model(client, auth):
    trip = _generated_itinerary(client, auth, needs=["no_stay"])
    root = f"/api/v1/itineraries/{trip['id']}"
    text = (
        "There will be three of us altogether on this getaway, counting me. "
        "Then I would rather cap the whole getaway at forty thousand rupees, all in."
    )
    preview = _chat_preview(client, auth, root, text)
    assert preview["plan"]["trip_preferences"]["group_size"] == 3
    assert preview["diff"]["trip_budget"] == 40000
    assert preview["plan"]["totals"]["total"] <= 40000


def test_city_changes_are_versioned_and_reopened_with_the_right_city(client, auth):
    original = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{original['id']}"
    text = "Add one day in Islamabad"
    preview = _chat_preview(client, auth, root, text)
    assert [leg["city"] for leg in preview["plan"]["trip_preferences"]["multi"]] == ["lahore", "islamabad"]
    assert len(preview["plan"]["days"]) == 3
    reply = _apply_preview(client, auth, root, text, preview)
    assert reply.status_code == 200, reply.text
    text = "Remove Lahore"
    preview = _chat_preview(client, auth, root, text)
    reply = _apply_preview(client, auth, root, text, preview)
    assert reply.status_code == 200, reply.text
    assert client.get(root, headers=auth).json()["city_id"] == "islamabad"
    restored = client.post(root + "/versions/restore", headers=auth, json={"version": 1})
    assert restored.status_code == 200, restored.text
    assert client.get(root, headers=auth).json()["city_id"] == "lahore"


def test_too_low_total_budget_is_rejected_without_mutating_the_plan(client, auth):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "Set the total budget to Rs 1"})
    assert response.status_code == 400, response.text
    assert client.get(root, headers=auth).json()["preferences"]["budget"] == trip["preferences"]["budget"]
    assert client.get(root + "/replan/history", headers=auth).json() == []


def test_preview_token_prevents_applying_against_new_progress(client, auth):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    text = "Set the total budget to Rs 450,000"
    preview = _chat_preview(client, auth, root, text)
    first = _first_stop(trip["plan"])
    saved = client.put(root + "/progress", headers=auth, json={"day": 1, "completed_stop_ids": [first["id"]]})
    assert saved.status_code == 200
    reply = _apply_preview(client, auth, root, text, preview)
    assert reply.status_code == 409, reply.text
    assert client.get(root, headers=auth).json()["preferences"]["budget"] == 500000


def test_food_preference_and_natural_endpoint_requests(client, auth):
    trip = _generated_itinerary(client, auth)
    root = f"/api/v1/itineraries/{trip['id']}"
    text = "Change food preference to Japanese"
    preview = _chat_preview(client, auth, root, text)
    assert preview["plan"]["trip_preferences"]["food_pref"] == "japanese"
    assert _apply_preview(client, auth, root, text, preview).status_code == 200
    text = "Start day 2 at Lahore Fort"
    preview = _chat_preview(client, auth, root, text)
    assert preview["plan"]["days"][1]["items"][0]["title"] == "Lahore Fort"
    assert preview["plan"]["days"][1]["start_override"]["name"] == "Lahore Fort"


def test_different_departure_and_arrival_cities_have_a_timed_route_and_cost(client, auth):
    initial = _generated_itinerary(client, auth, days=3)
    root = f"/api/v1/itineraries/{initial['id']}"
    text = "Start trip in Islamabad and finish in Murree"
    preview = _chat_preview(client, auth, root, text)
    route = preview["plan"]["route"]
    assert [(hop["from"], hop["to"]) for hop in route] == [("Islamabad", "Lahore"), ("Lahore", "Murree")]
    assert preview["plan"]["totals"]["travel_to_city"] == sum(h["cost"] for h in route)
    assert preview["plan"]["days"][-1]["items"][-1]["title"] == "Lahore to Murree"
    assert (answer := _apply_preview(client, auth, root, text, preview)).status_code == 200, answer.text


def test_today_only_refreshes_gps_inside_the_city_after_explicit_sharing(client, auth):
    import datetime as dt

    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).date().isoformat()
    initial = _generated_itinerary(client, auth, start_date=max(today, dt.date.today().isoformat()))
    root = f"/api/v1/itineraries/{initial['id']}"
    first = _first_stop(initial["plan"])
    text = f"Remove {first['name']} on day 1"
    location = {"lat": 31.5400, "lon": 74.3600}
    data = {"request_text": text, "selected_day": 1, "location": location}
    before = client.post(root + "/replan/chat", headers=auth, json=data)
    assert before.status_code == 200, before.text
    assert all(c["kind"] != "route_location" for c in before.json()["preview"]["resolved_changes"])

    shared = client.put(
        root + "/progress",
        headers=auth,
        json={
            "day": 1,
            "current_lat": 31.52,
            "current_lon": 74.36,
            "reroute": True,
        },
    )
    assert shared.status_code == 200, shared.text
    updated = client.post(root + "/replan/chat", headers=auth, json=data)
    assert updated.status_code == 200, updated.text
    refreshed = updated.json()["preview"]
    if initial["plan"]["days"][0]["date"] == today:
        assert refreshed["resolved_changes"][-1]["kind"] == "route_location"
        assert "origin=31.540000,74.360000" in refreshed["plan"]["days"][0]["route_url"]
        assert client.get(root, headers=auth).json()["plan"]["execution"]["current_lat"] == 31.52
    far = client.post(
        root + "/replan/chat",
        headers=auth,
        json={
            **data,
            "location": {"lat": 33.68, "lon": 73.04},
        },
    )
    assert far.status_code == 200, far.text
    assert all(c["kind"] != "route_location" for c in far.json()["preview"]["resolved_changes"])


def test_shortening_a_multicity_trip_to_one_day_shows_the_omitted_city(client, auth):
    trip = _generated_itinerary(
        client, auth, days=4, multi=[{"city": "lahore", "days": 2}, {"city": "islamabad", "days": 2}]
    )
    root = f"/api/v1/itineraries/{trip['id']}"
    result = _chat_preview(client, auth, root, "Shorten the trip to one day")
    assert result["diff"]["removed_days"] == [2, 3, 4]
    assert any("Islamabad" in line for line in result["diff"]["settings"])
    assert result["plan"]["trip_preferences"]["multi"] == []


def test_clearing_two_days_preserves_other_days(client, auth):
    trip = _generated_itinerary(client, auth, days=3)
    root = f"/api/v1/itineraries/{trip['id']}"
    result = _chat_preview(client, auth, root, "Clear upcoming stops on days 2 and 3")
    assert result["diff"]["cleared_days"] == [2, 3]
    assert len(result["plan"]["days"]) == 3
    assert all(not any(item["kind"] == "stop" for item in day["items"]) for day in result["plan"]["days"][1:])
    assert _first_stop(result["plan"]) == _first_stop(trip["plan"])


@pytest.mark.parametrize("cleared", ["day 2", "days 1 and 2"])
def test_clearing_days_reconnects_the_next_day_to_a_real_remaining_stop(client, auth, cleared):
    trip = _generated_itinerary(client, auth, days=3, needs=["no_stay"])
    root = f"/api/v1/itineraries/{trip['id']}"
    preview = _chat_preview(client, auth, root, f"Clear upcoming stops on {cleared}")
    days = preview["plan"]["days"]
    origins = [item for item in days[2]["items"] if item["kind"] == "start"]
    assert 3 in preview["diff"]["affected_days"]
    if cleared == "day 2":
        previous = [item for item in days[0]["items"] if item["kind"] == "stop"][-1]
        assert [(item["lat"], item["lon"]) for item in origins] == [(previous["lat"], previous["lon"])]
    else:
        assert not origins


def test_feasible_budget_cut_previews_a_cheaper_plan(client, auth):
    initial = _generated_itinerary(client, auth, hotel_tier="luxury")
    root = f"/api/v1/itineraries/{initial['id']}"
    assert initial["total_cost"] > 25000
    preview = _chat_preview(client, auth, root, "Set the total budget to Rs 25,000")
    assert preview["plan"]["totals"]["total"] <= 25000
    assert preview["plan"]["totals"]["hotel"] != "luxury"
    assert client.get(root, headers=auth).json()["total_cost"] == initial["total_cost"]


def test_multicity_food_opt_in_reprices_meals(client, auth):
    trip = _generated_itinerary(
        client,
        auth,
        days=3,
        multi=[{"city": "lahore", "days": 2}, {"city": "islamabad", "days": 1}],
        include_food=False,
    )
    root = f"/api/v1/itineraries/{trip['id']}"
    preview = _chat_preview(client, auth, root, "Include food")
    totals = preview["plan"]["totals"]
    assert totals["meals"] > 0
    assert all(row["meals"] > 0 for row in totals["per_day"])
    assert "meals" not in totals["not_included"]


def test_rerouting_from_a_location_can_be_undone(client, auth):
    trip = _generated_itinerary(client, auth)
    url = f"/api/v1/itineraries/{trip['id']}"
    body = {"day": 1, "reroute": True, "current_lat": 31.52, "current_lon": 74.36}
    response = client.put(url + "/progress", headers=auth, json=body)
    assert response.status_code == 200, response.text
    versions = client.get(url + "/versions", headers=auth).json()
    assert len(versions) == 1 and "location" in versions[0]["reason"]
    assert versions[0]["plan"]["days"] == trip["plan"]["days"]
