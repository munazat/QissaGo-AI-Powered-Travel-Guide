"""Hotels and food added to finished plans; failures never break plan creation."""

import datetime as dt

import pytest

from app.agents.orchestrator import Orchestrator
from app.schemas.preferences import TripPreferences
from app.services import nearby, osm, plan_extras

START = dt.date.today() + dt.timedelta(days=40)
API = "/api/v1"


def plans(catalog, **kw):
    base = dict(city="lahore", days=3, budget=150_000, group_type="couple", group_size=2)
    prefs = TripPreferences(start_date=START, interests_answered=True, **{**base, **kw})
    return Orchestrator().run(prefs, catalog)


@pytest.fixture
def fake_osm(monkeypatch):
    calls = []

    def hotels(city, lat, lon, tier=None):
        calls.append(("hotels", tier))
        return [
            {"name": f"{tier} hotel {i}", "tier": tier, "price_per_night": 9000, "estimated": True} for i in range(7)
        ]

    def food(city, lat, lon, pref=None):
        calls.append(("food", pref))
        return [
            {"name": f"{pref} place {i}", "lat": lat, "lon": lon, "meal_pp": 600, "estimated": True} for i in range(5)
        ]

    monkeypatch.setattr(nearby, "hotels", hotels)
    monkeypatch.setattr(nearby, "food", food)
    return calls


@pytest.fixture
def offline(monkeypatch):
    calls = []

    def down(*a):
        calls.append(a)
        raise osm.OsmUnavailable("down")

    monkeypatch.setattr(nearby, "hotels", down)
    monkeypatch.setattr(nearby, "food", down)
    return calls


def test_hotels_and_food_added(catalog, fake_osm):
    r = plans(catalog, hotel_tier="mid", food_pref="desi")
    plan_extras.add_extras(r["plans"], r["prefs"])
    for p in r["plans"]:
        assert len(p["plan"]["hotels"]) == 5
        assert all(h["tier"] == "mid" and h["estimated"] for h in p["plan"]["hotels"])
        assert all(len(d["food"]) == 3 and d["food"][0]["name"].startswith("desi") for d in p["plan"]["days"])
        assert "extras_note" not in p["plan"]


def test_lookups_are_shared_between_plans(catalog, fake_osm):
    r = plans(catalog)
    plan_extras.add_extras(r["plans"], r["prefs"])
    # 3 plans x (1 hotel + 3 days x lunch and dinner) would be 21; shared areas need fewer calls
    assert len(fake_osm) < 21


def test_one_day_trip_has_food_but_no_hotels(catalog, fake_osm):
    r = plans(catalog, days=1)
    plan_extras.add_extras(r["plans"], r["prefs"])
    for p in r["plans"]:
        assert "hotels" not in p["plan"] and "hotel_pick" not in p["plan"]
        assert len(p["plan"]["days"][0]["food"]) == 3  # lunch suggestions even on a day trip


def test_no_hotels_when_staying_somewhere(catalog, fake_osm):
    r = plans(catalog, stay_name="Gulberg", stay_lat=31.51, stay_lon=74.34)
    plan_extras.add_extras(r["plans"], r["prefs"])
    assert all("hotels" not in p["plan"] for p in r["plans"])
    r = plans(catalog, needs=["no_stay"])
    plan_extras.add_extras(r["plans"], r["prefs"])
    assert all("hotels" not in p["plan"] for p in r["plans"])


def test_no_hotels_found(catalog, monkeypatch):
    monkeypatch.setattr(nearby, "hotels", lambda *a: [])
    monkeypatch.setattr(nearby, "food", lambda *a: [])
    r = plans(catalog)
    plan_extras.add_extras(r["plans"], r["prefs"])
    assert all(p["plan"]["hotels"] == [] and "extras_note" not in p["plan"] for p in r["plans"])


def test_offline_marks_every_plan(catalog, offline):
    r = plans(catalog, home_city="karachi")
    plan_extras.add_extras(r["plans"], r["prefs"])
    assert offline  # the lookups were tried
    for p in r["plans"]:
        assert p["plan"]["extras_note"] == plan_extras.UNAVAILABLE
        assert p["plan"]["hotels"] == []


def test_food_on_the_way_for_long_road_trips(catalog, fake_osm):
    r = plans(catalog, home_city="karachi", food_pref="desi")
    plan_extras.add_extras(r["plans"], r["prefs"])
    way = r["plans"][0]["plan"]["on_the_way"]
    assert len(way) == 3 and way[0]["where"] == "in Bahawalpur"  # a city on the road from Karachi


def test_no_food_on_the_way_without_road_trip(catalog, fake_osm):
    r = plans(catalog)
    plan_extras.add_extras(r["plans"], r["prefs"])
    assert r["plans"][0]["plan"]["on_the_way"] == []


def test_generate_works_offline(client, auth):
    prefs = {
        "city": "lahore",
        "days": 2,
        "start_date": START.isoformat(),
        "group_type": "couple",
        "budget": 120000,
    }
    r = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})
    assert r.status_code == 200, r.text
    plan = r.json()["itineraries"][0]["plan"]
    assert plan["extras_note"] == plan_extras.UNAVAILABLE
