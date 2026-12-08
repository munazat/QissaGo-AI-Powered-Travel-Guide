"""A12: replanning can change what the total counts (fuel, the trip to the city, hotels) through
preview then apply, keeping every stop; unclear requests say so and give example phrases."""

import datetime as dt

import pytest

from app.replanning.contracts import ChangeKind
from app.replanning.parser import NOT_UNDERSTOOD, UnsupportedReplanWording, cost_change, parse_changes

API = "/api/v1"


@pytest.mark.parametrize(
    "text,context",
    [
        ("do not include fuel", {"include_fuel": False}),
        ("Don't include the fuel cost", {"include_fuel": False}),
        ("remove travel cost", {"include_travel": False}),
        ("leave out the travel", {"include_travel": False}),
        ("include fuel again", {"include_fuel": True}),
        ("don't include hotel cost", {"include_stay": False}),
        ("do not include fuel or hotel costs", {"include_fuel": False, "include_stay": False}),
    ],
)
def test_cost_phrases(text, context):
    change = cost_change(text)
    assert change.kind == ChangeKind.UPDATE_COSTS and change.context == context
    assert parse_changes(text) == [change]


def test_place_requests_are_not_cost_changes():
    assert cost_change("remove Lahore Fort") is None
    assert parse_changes("do not include Lahore Fort")[0].kind == ChangeKind.REMOVE


def test_unclear_request_does_not_prescribe_exact_wording():
    with pytest.raises(UnsupportedReplanWording) as err:
        parse_changes("make it nicer somehow")
    assert str(err.value) == NOT_UNDERSTOOD
    assert "itinerary hasn’t changed" in NOT_UNDERSTOOD


def _road_trip(client, auth) -> dict:
    r = client.post(
        f"{API}/itineraries/generate",
        headers=auth,
        json={
            "preferences": {
                "city": "lahore",
                "days": 2,
                "start_date": (dt.date.today() + dt.timedelta(days=20)).isoformat(),
                "group_type": "couple",
                "group_size": 2,
                "budget": 400000,
                "interests_answered": True,
                "home_city": "islamabad",
                "travel_mode": "car",
                "include_fuel": True,
            }
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["itineraries"][0]


def _stop_ids(plan):
    return [i["id"] for d in plan["days"] for i in d["items"] if i["kind"] == "stop"]


def test_do_not_include_fuel_previews_then_applies(client, auth):
    it = _road_trip(client, auth)
    url = f"{API}/itineraries/{it['id']}"
    before = it["plan"]
    assert before["totals"]["travel_to_city"] > 0 and "travel_to_city" not in before["totals"]["not_included"]

    preview = client.post(f"{url}/replan/preview", headers=auth, json={"request_text": "do not include fuel"})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["diff"]["message"] == "Your stops stay the same."
    assert _stop_ids(body["plan"]) == _stop_ids(before)
    assert body["plan"]["totals"]["total"] == before["totals"]["total"] - before["totals"]["travel_to_city"]
    assert client.get(url, headers=auth).json()["plan"]["totals"] == before["totals"]  # nothing saved yet

    applied = client.post(f"{url}/replan", headers=auth, json={"request_text": "do not include fuel"})
    assert applied.status_code == 200, applied.text
    saved = client.get(url, headers=auth).json()["plan"]
    assert saved["totals"]["total"] == body["plan"]["totals"]["total"]
    assert saved["cost_choices"] == {"include_fuel": False}

    # a later change keeps the choice
    again = client.post(f"{url}/replan/preview", headers=auth, json={"request_text": "start later by 30 minutes"})
    assert again.status_code == 200, again.text
    assert again.json()["plan"]["totals"]["travel_to_city"] == saved["totals"]["travel_to_city"]
    assert again.json()["plan"]["totals"]["total"] == saved["totals"]["total"]


def test_remove_travel_cost(client, auth):
    it = _road_trip(client, auth)
    url = f"{API}/itineraries/{it['id']}"
    preview = client.post(f"{url}/replan/preview", headers=auth, json={"request_text": "remove travel cost"}).json()
    assert preview["plan"]["totals"]["travel_to_city"] == 0
    assert _stop_ids(preview["plan"]) == _stop_ids(it["plan"])


def test_unclear_replan_leaves_the_saved_itinerary_untouched(client, auth):
    it = _road_trip(client, auth)
    r = client.post(
        f"{API}/itineraries/{it['id']}/replan/preview", headers=auth, json={"request_text": "make it nicer somehow"}
    )
    assert r.status_code == 400
    assert r.json()["detail"] == NOT_UNDERSTOOD
    saved = client.get(f"{API}/itineraries/{it['id']}", headers=auth)
    assert _stop_ids(saved.json()["plan"]) == _stop_ids(it["plan"])
