"""Multi-city trips: finding the cities in chat, days per city, joined plans and road trips between them."""

import datetime as dt

import pytest

from app.agents.intake.conversation import handle_turn
from app.agents.intake.details import find_cities
from app.agents.multi_city import hops, run_multi
from app.schemas.preferences import CityDays, TripPreferences
from app.services.llm import NoLLM

TODAY = dt.date(2026, 10, 13)
START = dt.date.today() + dt.timedelta(days=40)
API = "/api/v1"


def chat(catalog, *texts, prefs=None, awaiting="city"):
    prefs, turn = prefs or TripPreferences(), None
    for t in texts:
        turn = handle_turn(prefs, awaiting, catalog, TODAY, NoLLM(), text=t)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def trip(**kw):
    base = dict(
        city="lahore",
        days=4,
        start_date=START,
        group_type="couple",
        group_size=2,
        budget=400_000,
        interests_answered=True,
        multi=[CityDays(city="lahore", days=2), CityDays(city="islamabad", days=2)],
    )
    return TripPreferences(**{**base, **kw})


@pytest.mark.parametrize(
    "text,expected",
    [
        ("3 days in Lahore and 2 in Islamabad", [("lahore", 3), ("islamabad", 2)]),
        ("Lahore and Islamabad", [("lahore", None), ("islamabad", None)]),
        ("from Karachi to Lahore and Islamabad", [("lahore", None), ("islamabad", None)]),
        ("Hunza for 3 days then Skardu for 2 days", [("hunza", 3), ("skardu", 2)]),
        ("just Lahore", [("lahore", None)]),
    ],
)
def test_find_cities(catalog, text, expected):
    assert find_cities(text, catalog) == expected


def test_chat_asks_days_per_city(catalog):
    t = chat(catalog, "I want to see Lahore and Islamabad")
    assert t.awaiting == "start"  # where the trip starts comes first
    t = chat(catalog, "I want to see Lahore and Islamabad", "Already there")
    assert t.awaiting == "multi_days" and t.reply.endswith("How many days in Lahore?")
    t = chat(catalog, "I want to see Lahore and Islamabad", "Already there", "2")
    assert t.reply.endswith("How many days in Islamabad?")
    t = chat(catalog, "I want to see Lahore and Islamabad", "Already there", "2", "three")
    p = t.preferences
    assert [(c.city, c.days) for c in p.multi] == [("lahore", 2), ("islamabad", 3)]
    assert p.days == 5 and p.city == "lahore" and t.awaiting == "start_date"


def test_days_given_in_one_message(catalog):
    t = chat(catalog, "3 days in Lahore and 2 in Islamabad", "Already there")
    assert t.preferences.days == 5 and t.awaiting == "start_date"


def test_too_many_days_in_total(catalog):
    t = chat(catalog, "Lahore and Islamabad", "Already there", "5", "4")
    assert "longest trip" in t.reply and t.awaiting == "multi_days"
    assert t.preferences.days is None


def test_multi_city_skips_single_stay_question(catalog):
    t = chat(catalog, "3 days in Lahore and 2 in Islamabad")
    assert t.preferences.stay_answered


def test_hops_with_home_city():
    into, back = hops(trip(home_city="karachi"))
    assert into == [("karachi", "lahore"), ("lahore", "islamabad")] and back == ("islamabad", "karachi")
    into, back = hops(trip(home_city="islamabad"))  # going home is the last city
    assert into == [("islamabad", "lahore"), ("lahore", "islamabad")] and back is None
    into, back = hops(trip())
    assert into == [None, ("lahore", "islamabad")] and back is None


def test_joined_plan(catalog):
    r = run_multi(trip(home_city="karachi"), catalog, extras=False)
    assert len(r["plans"]) == 3 and r["plans"][0]["label"] == "Best match"
    for p in r["plans"]:
        plan = p["plan"]
        assert [d["day"] for d in plan["days"]] == [1, 2, 3, 4]
        assert [d["city"] for d in plan["days"]] == ["Lahore", "Lahore", "Islamabad", "Islamabad"]
        assert plan["days"][0]["items"][0]["title"] == "Karachi to Lahore"
        travel = plan["days"][2]["items"][0]
        assert travel["kind"] == "travel" and travel["title"] == "Lahore to Islamabad"
        assert travel["leg"]["km"] > 250 and travel["leg"]["minutes"] > 180 and travel["leg"]["cost"] > 0
        assert [h["to"] for h in plan["route"]] == ["Lahore", "Islamabad", "Karachi"]
        t = plan["totals"]
        assert t["travel_to_city"] == sum(h["cost"] for h in plan["route"])
        assert len(t["per_day"]) == 4
        assert sum(d["total"] for d in t["per_day"]) + t["travel_to_city"] == t["total"]
        assert t["per_day"][1]["stay"] > 0  # night in Islamabad after moving on
        assert t["left"] == t["budget"] - t["counted"]
        assert plan["cities"] == ["Lahore", "Islamabad"]


def test_dates_follow_on(catalog):
    days = run_multi(trip(), catalog, extras=False)["plans"][0]["plan"]["days"]
    dates = [dt.date.fromisoformat(d["date"]) for d in days]
    assert dates == [START + dt.timedelta(days=i) for i in range(4)]


def test_places_and_food_scope_multi(catalog):
    t = run_multi(trip(home_city="karachi", budget_scope="places_food"), catalog, extras=False)["plans"][0]
    totals = t["plan"]["totals"]
    # Hotel and travel are left out of the total, the budget check and "left over" alike.
    assert totals["counted"] == totals["total"]
    assert totals["not_included"] == {"stay": totals["stay"], "travel_to_city": totals["travel_to_city"]}
    parts = ("entries", "transport", "jeep", "meals")
    assert totals["total"] == sum(totals[k] for k in parts)


def test_generate_multi_city_api(client, auth):
    prefs = trip().model_dump(mode="json")
    r = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})
    assert r.status_code == 200, r.text
    its = r.json()["itineraries"]
    assert len(its) == 3 and len(its[0]["plan"]["days"]) == 4
    assert its[0]["city_name"] == "Lahore + Islamabad"


def stop_ids(day):
    return [i["id"] for i in day["items"] if i["kind"] == "stop"]


@pytest.mark.parametrize("text", ["add a day in islamabad", "add one more day to islamabad"])
def test_adding_a_day_to_the_last_city_keeps_the_first_city(client, auth, text):
    prefs = trip().model_dump(mode="json")
    made = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs}).json()["itineraries"][
        0
    ]
    root = f"{API}/itineraries/{made['id']}"
    r = client.post(root + "/replan/chat", headers=auth, json={"request_text": text})
    assert r.status_code == 200, r.text
    preview = r.json()["preview"]
    days = preview["plan"]["days"]
    assert len(days) == 5
    for before, after in zip(made["plan"]["days"][:2], days[:2], strict=True):
        assert stop_ids(before) == stop_ids(after)
    assert min(preview["diff"]["affected_days"]) >= 3


def test_adding_a_city_to_a_one_city_trip_keeps_its_days(client, auth):
    from tests.test_replanning import _apply_preview, _chat_preview

    legs = [CityDays(city="lahore", days=1), CityDays(city="islamabad", days=4)]
    prefs = trip(days=5, budget=150_000, interests=["adventure"], multi=legs).model_dump(mode="json")
    plans = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs}).json()
    root = f"{API}/itineraries/{plans['itineraries'][0]['id']}"
    preview = _chat_preview(client, auth, root, "remove islamabad")
    one_city = _apply_preview(client, auth, root, "remove islamabad", preview).json()["plan"]
    r = client.post(root + "/replan/chat", headers=auth, json={"request_text": "add a day in murree"})
    assert r.status_code == 200, r.text
    days = r.json()["preview"]["plan"]["days"]
    assert len(days) == len(one_city["days"]) + 1
    for before, after in zip(one_city["days"], days, strict=False):
        assert stop_ids(before) == stop_ids(after)
