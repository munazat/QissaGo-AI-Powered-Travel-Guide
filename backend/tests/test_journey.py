"""Single-city trips from another city show the road trip there (day 1) and home (last day)."""

import datetime as dt

from app.agents.multi_city import add_journey
from app.agents.orchestrator import Orchestrator
from app.schemas.preferences import TripPreferences

START = dt.date.today() + dt.timedelta(days=40)


def trip(**kw):
    base = dict(
        city="lahore",
        days=3,
        start_date=START,
        group_type="couple",
        group_size=2,
        budget=300_000,
        interests_answered=True,
    )
    return TripPreferences(**{**base, **kw})


def plans_for(catalog, prefs):
    plans = Orchestrator().run(prefs, catalog)["plans"]
    add_journey(plans, prefs, catalog)
    return plans


def test_journey_there_and_back(catalog):
    for p in plans_for(catalog, trip(home_city="islamabad")):
        days = p["plan"]["days"]
        first, last = days[0]["items"][0], days[-1]["items"][-1]
        assert first["kind"] == "travel" and first["title"] == "Islamabad to Lahore"
        assert last["kind"] == "travel" and last["title"] == "Lahore to Islamabad"
        assert first["leg"]["km"] > 200 and first["leg"]["minutes"] > 0
        assert len(p["plan"]["route"]) == 2


def test_no_journey_when_already_there(catalog):
    for p in plans_for(catalog, trip()):
        assert all(i["kind"] != "travel" for d in p["plan"]["days"] for i in d["items"])
        assert "route" not in p["plan"]


def test_no_journey_for_same_or_unknown_city(catalog):
    for home in ("lahore", "nowhere"):
        prefs = trip()
        prefs.home_city = home
        for p in plans_for(catalog, prefs):
            assert all(i["kind"] != "travel" for d in p["plan"]["days"] for i in d["items"])


def test_journey_cost_not_counted_twice(catalog):
    prefs = trip(home_city="islamabad")
    before = Orchestrator().run(prefs, catalog)["plans"][0]["plan"]["totals"]["total"]
    after = plans_for(catalog, prefs)[0]["plan"]["totals"]["total"]
    assert before == after


def test_generate_api_adds_journey(client, auth):
    prefs = trip(home_city="islamabad", budget_scope="all").model_dump(mode="json")
    r = client.post("/api/v1/itineraries/generate", json={"preferences": prefs}, headers=auth)
    assert r.status_code in (200, 201), r.text
    days = r.json()["itineraries"][0]["plan"]["days"]
    assert days[0]["items"][0]["kind"] == "travel"
