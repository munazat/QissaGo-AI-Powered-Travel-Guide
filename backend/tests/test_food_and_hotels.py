"""Named restaurants and hotels inside the plan: lunch near the place before it, a meal stop on the
road trip, the suggested hotel at the start and end of each day, and the city-wide lists behind them."""

import datetime as dt

import pytest

from app.agents.multi_city import add_journey
from app.agents.orchestrator import Orchestrator
from app.core.config import get_settings
from app.schemas.preferences import TripPreferences
from app.services import nearby, osm, plan_extras

START = dt.date.today() + dt.timedelta(days=40)


def trip(**kw):
    base = dict(
        city="lahore",
        days=3,
        start_date=START,
        group_type="family",
        group_size=4,
        budget=400_000,
        interests_answered=True,
        hotel_tier="mid",
    )
    return TripPreferences(**{**base, **kw})


@pytest.fixture
def fake_osm(monkeypatch):
    def hotels(city, lat, lon, tier=None):
        return [{"name": f"Hotel {i}", "tier": tier, "price_per_night": 9000, "lat": lat, "lon": lon} for i in range(3)]

    def food(city, lat, lon, pref=None):
        return [
            {"name": f"Karahi {round(lat, 2)} {i}", "meal_pp": 600, "km": 0.3, "lat": lat, "lon": lon} for i in range(4)
        ]

    monkeypatch.setattr(nearby, "hotels", hotels)
    monkeypatch.setattr(nearby, "food", food)


def build(catalog, prefs):
    r = Orchestrator().run(prefs, catalog)
    add_journey(r["plans"], prefs, catalog)
    plan_extras.add_extras(r["plans"], r["prefs"])
    return r["plans"]


def items(day, kind=None, type_=None):
    return [
        i for i in day["items"] if (kind is None or i["kind"] == kind) and (type_ is None or i.get("type") == type_)
    ]


# ------------------------------------------------------------------ lunch
def test_food_point_is_the_place_before_lunch():
    day = {
        "items": [
            {"kind": "stop", "name": "Fort", "lat": 1, "lon": 1},
            {"kind": "break", "type": "lunch"},
            {"kind": "stop", "name": "Museum", "lat": 2, "lon": 2},
        ]
    }
    assert plan_extras.food_point(day)["name"] == "Fort"
    day["items"] = day["items"][1:]  # lunch first: the next place
    assert plan_extras.food_point(day)["name"] == "Museum"
    day["items"] = [
        {"kind": "stop", "name": "A", "lat": 1, "lon": 1},
        {"kind": "stop", "name": "B", "lat": 3, "lon": 3},
    ]
    assert plan_extras.food_point(day) == {"lat": 2, "lon": 2, "name": ""}  # no lunch break: the middle
    assert plan_extras.food_point({"items": []}) is None


def test_every_lunch_names_a_restaurant_with_cost(catalog, fake_osm):
    for p in build(catalog, trip()):  # all three plans
        lunches = [lu for d in p["plan"]["days"] for lu in items(d, type_="lunch")]
        assert lunches
        for lu in lunches:
            assert lu["title"].startswith("Lunch at Karahi")
            assert lu["meal_cost"] == 600 * 4 and lu["place"]["meal_pp"] == 600
            assert lu["near"]  # the place visited just before


def test_lunch_stays_plain_when_no_food_found(catalog, monkeypatch, fake_osm):
    monkeypatch.setattr(nearby, "food", lambda *a: [])
    for p in build(catalog, trip()):
        for d in p["plan"]["days"]:
            assert all(lu["title"] == "Lunch" and "place" not in lu for lu in items(d, type_="lunch"))


def test_meal_stop_on_the_road_trip(catalog, fake_osm):
    plan = build(catalog, trip(home_city="karachi"))[0]["plan"]
    road = plan["days"][0]["items"][0]
    assert road["kind"] == "travel" and road["near"] == "in Bahawalpur"
    assert road["place"]["name"].startswith("Karahi") and road["meal_cost"] == 2400


def test_no_meal_stop_for_short_road_trips(catalog, fake_osm):
    plan = build(catalog, trip(home_city="islamabad"))[0]["plan"]  # long enough for a stop
    short = build(catalog, trip(city="islamabad", home_city="murree"))[0]["plan"]
    assert "place" in plan["days"][0]["items"][0]
    assert "place" not in short["days"][0]["items"][0]


# ------------------------------------------------------------------ hotel
def test_suggested_hotel_starts_and_ends_each_day(catalog, fake_osm):
    for p in build(catalog, trip()):
        plan, days = p["plan"], p["plan"]["days"]
        assert plan["hotel_pick"]["name"] == "Hotel 0"
        for i, d in enumerate(days):
            assert items(d, "start")[0]["title"] == "Hotel 0"
            backs = items(d, "return")
            assert (backs[0]["title"] == "Back to Hotel 0") if i < len(days) - 1 else not backs


def test_hotel_comes_after_the_road_trip(catalog, fake_osm):
    d1 = build(catalog, trip(home_city="islamabad"))[0]["plan"]["days"][0]["items"]
    assert d1[0]["kind"] == "travel" and d1[1]["kind"] == "start" and d1[1]["title"] == "Hotel 0"


def test_suggested_hotel_prices_its_route_without_charging_for_the_room_twice(catalog, fake_osm):
    prefs = trip()
    before = Orchestrator().run(prefs, catalog)["plans"][0]["plan"]["totals"]
    plan = build(catalog, prefs)[0]["plan"]
    totals = plan["totals"]
    assert totals["stay"] == before["stay"]
    assert totals["transport"] == sum(
        item["leg"]["cost"]
        for day in plan["days"]
        for item in day["items"]
        if item["kind"] in ("stop", "return") and item.get("leg")
    )
    assert totals["total"] - before["total"] == totals["transport"] - before["transport"]
    for day in plan["days"]:
        hotel = plan["hotel_pick"]
        assert (hotel["lat"], hotel["lon"]) == (items(day, "start")[0]["lat"], items(day, "start")[0]["lon"])
        assert items(day, "stop")[0]["leg"]["minutes"] > 0


def test_own_stay_is_not_replaced(catalog, fake_osm):
    prefs = trip(stay_name="Gulberg", stay_lat=31.51, stay_lon=74.34, stay_answered=True)
    for p in build(catalog, prefs):
        assert "hotel_pick" not in p["plan"]
        assert all(i.get("title") != "Hotel 0" for d in p["plan"]["days"] for i in d["items"])


def test_no_hotel_needed(catalog, fake_osm):
    for p in build(catalog, trip(needs=["no_stay"])):
        assert "hotel_pick" not in p["plan"]


# ------------------------------------------------------------------ city lists
CITY = {
    "id": "lahore",
    "name": "Lahore",
    "lat": 31.55,
    "lon": 74.34,
    "hotel_budget": 6000,
    "hotel_mid": 14000,
    "meal_pp_day": 1800,
}


def row(name, lat, lon, kind="restaurant"):
    return {"name": name, "lat": str(lat), "lon": str(lon), "type": kind, "extratags": {}}


@pytest.fixture
def nominatim(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "CACHE_DIR", tmp_path / "osm")
    monkeypatch.setattr(get_settings(), "live_osm", True)
    calls = []

    def fake(params):
        calls.append(params["q"])
        if params.get("limit") == 50:  # the city list
            return [
                row("Butt Karahi", 31.551, 74.341),
                row("Restaurant", 31.551, 74.341),
                row("Far Grill", 31.60, 74.40),
                row("Pearl Hotel", 31.552, 74.338, "hotel"),
            ]
        return []

    monkeypatch.setattr(osm, "nominatim", fake)
    monkeypatch.setattr(osm, "overpass", lambda q: (_ for _ in ()).throw(osm.requests.ConnectionError()))
    return calls


def test_city_list_gives_named_places_nearest_first(nominatim):
    found = nearby.food(CITY, 31.55, 74.34)
    assert found[0]["name"] == "Butt Karahi" and "Restaurant" not in [f["name"] for f in found]
    assert nearby.food(CITY, 31.55, 74.34)  # second call
    assert len(nominatim) == len(nearby.POOL_TERMS[nearby.FOOD_TYPES])  # list fetched once, then cached


def test_hotels_from_city_list(nominatim):
    assert [h["name"] for h in nearby.hotels(CITY, 31.55, 74.34)] == ["Pearl Hotel"]


def test_far_point_falls_back_to_wider_city_list(nominatim):
    found = nearby.food(CITY, 31.62, 74.42, radius_m=1500)  # nothing within 1.5 km, Far Grill within 4.5
    assert [f["name"] for f in found] == ["Far Grill"]


def test_city_without_coordinates_skips_the_list(nominatim):
    assert nearby.food({"id": "x", "meal_pp_day": 1800}, 31.55, 74.34) == []
    assert all(q != "biryani" for q in nominatim)  # only the search around the point ran


def test_generic_names_are_skipped():
    assert nearby._place({"name": "Hotel", "lat": 1, "lon": 1}) is None
    assert nearby._place({"name": "Avari Hotel", "lat": 1, "lon": 1})["name"] == "Avari Hotel"


def test_warm_fills_lists_and_survives_failures(nominatim, monkeypatch):
    nearby.warm([CITY])
    assert len(nominatim) == sum(len(t) for t in nearby.POOL_TERMS.values())
    monkeypatch.setattr(get_settings(), "live_osm", False)
    nearby.warm([{**CITY, "id": "other"}])  # nothing cached and no network: no error


# ------------------------------------------------------------------ dinner and late lunch
def stop(name, start, end, lat=31.5, lon=74.3):
    return {"kind": "stop", "name": name, "start": start, "end": end, "lat": lat, "lon": lon}


def test_free_time_becomes_lunch_when_there_is_no_lunch_break():
    day = {
        "items": [stop("Mall", "12:23", "14:23"), {"kind": "break", "type": "rest", "start": "14:23", "end": "17:46"}]
    }
    plan_extras.lunch_from_free_time(day)
    lunch, rest = day["items"][1], day["items"][2]
    assert (lunch["type"], lunch["start"], lunch["end"]) == ("lunch", "14:23", "15:08")
    assert rest["start"] == "15:08"


def test_late_or_short_free_time_is_left_alone():
    late = {"items": [stop("A", "09:00", "15:30"), {"kind": "break", "type": "rest", "start": "15:30", "end": "18:00"}]}
    short = {
        "items": [stop("A", "09:00", "13:00"), {"kind": "break", "type": "rest", "start": "13:00", "end": "13:40"}]
    }
    for day in (late, short):
        plan_extras.lunch_from_free_time(day)
        assert all(i.get("type") != "lunch" for i in day["items"])


def test_existing_lunch_is_kept():
    day = {"items": [{"kind": "break", "type": "lunch", "start": "12:30", "end": "13:15"}]}
    plan_extras.lunch_from_free_time(day)
    assert len(day["items"]) == 1


def test_dinner_after_last_place_moves_the_trip_back():
    day = {
        "items": [
            stop("Fort", "17:00", "19:00"),
            {"kind": "return", "type": "return", "title": "Back", "start": "19:00", "end": "19:30"},
        ]
    }
    plan_extras.add_dinner(day, {"name": "Butt Karahi", "meal_pp": 700}, 3)
    dinner, back = day["items"][1], day["items"][2]
    assert dinner["title"] == "Dinner at Butt Karahi" and dinner["meal_cost"] == 2100 and dinner["near"] == "Fort"
    assert (dinner["start"], dinner["end"]) == ("19:00", "20:00")
    assert (back["start"], back["end"]) == ("20:00", "20:30")


def test_no_dinner_after_a_very_late_place():
    day = {"items": [stop("Food Street", "21:00", "22:30")]}
    plan_extras.add_dinner(day, {"name": "X", "meal_pp": 700}, 2)
    assert len(day["items"]) == 1


def test_every_evening_gets_a_named_dinner(catalog, fake_osm):
    from app.agents.base import hm_to_min

    for p in build(catalog, trip()):
        for d in p["plan"]["days"]:
            dinners = items(d, type_="dinner")
            lunches = items(d, type_="lunch")
            last = [i for i in d["items"] if i["kind"] == "stop"][-1]
            if hm_to_min(last["end"]) < 17 * 60:  # no dinner before the evening
                assert not dinners
                continue
            assert len(dinners) == 1 and dinners[0]["title"].startswith("Dinner at ")
            if lunches and "place" in lunches[0]:
                assert dinners[0]["place"]["name"] != lunches[0]["place"]["name"]  # a different place


# ------------------------------------------------------------------ meal stop city
def test_way_city(catalog):
    from app.agents.intake.agent import way_city

    assert way_city(catalog, "lahore", "karachi")["id"] == "bahawalpur"
    assert way_city(catalog, "islamabad", "murree") is None  # nothing in between


def test_halfway_point_without_a_city_on_the_way(catalog, fake_osm):
    r = Orchestrator().run(trip(home_city="karachi"), catalog)
    r["prefs"]["way_city"] = None
    assert plan_extras.on_the_way(r["prefs"], plan_extras.Lookup())[0]["where"] == "halfway"
