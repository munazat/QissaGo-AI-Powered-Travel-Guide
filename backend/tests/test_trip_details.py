"""Planner with the new trip details: hotel tier, budget scope, taxi, stay and start points, rain."""

import datetime as dt

import pytest

from app.agents import costs
from app.agents import weather as weather_agent
from app.agents.budget import trip_totals
from app.agents.orchestrator import Orchestrator
from app.schemas.preferences import TripPreferences
from app.services import weather

START = dt.date.today() + dt.timedelta(days=40)
GULBERG = {"stay_name": "Gulberg", "stay_lat": 31.51, "stay_lon": 74.34}


def run(catalog, **kw):
    base = dict(city="lahore", days=3, budget=150_000, group_type="couple", group_size=2)
    prefs = TripPreferences(start_date=START, interests_answered=True, **{**base, **kw})
    return Orchestrator().run(prefs, catalog)


def stops(day):
    return [s for s in day["items"] if s["kind"] == "stop"]


def test_luxury_rate_is_above_mid(catalog):
    lahore = catalog.cities["lahore"]
    assert costs.hotel_rate(lahore, "luxury") > costs.hotel_rate(lahore, "mid") > costs.hotel_rate(lahore, "budget")


def test_taxi_costs_more_than_bus_for_two():
    bus = costs.travel_to_city("islamabad", "lahore", 2, "bus")
    taxi = costs.travel_to_city("islamabad", "lahore", 2, "taxi")
    assert taxi > bus > 0


@pytest.mark.parametrize("people,vehicles", [(1, 1), (4, 1), (5, 2), (6, 2), (8, 2), (9, 3)])
def test_taxi_cost_is_shared_by_group_and_scales_by_four_seat_vehicle(people, vehicles, monkeypatch):
    monkeypatch.setattr(costs.distances, "road_km", lambda _home, _destination: 100)

    fare = costs.travel_to_city("islamabad", "lahore", people, "taxi")

    assert costs.cars(people) == vehicles
    assert fare == 10_000 * vehicles


def test_intercity_fares_match_listed_market_prices(monkeypatch):
    monkeypatch.setattr(costs.distances, "road_km", lambda _home, _destination: 626)
    # Islamabad-Bahawalpur there and back: Rs 19,000-37,000 per car each way, Rs 3,100-4,050 a bus seat
    assert 76_000 <= costs.travel_to_city("islamabad", "bahawalpur", 6, "taxi") <= 148_000
    assert 6_200 <= costs.travel_to_city("islamabad", "bahawalpur", 1, "bus") <= 8_100


def test_chosen_hotel_tier_used_by_every_plan(catalog):
    result = run(catalog, hotel_tier="luxury", budget=600_000)
    assert {p["plan"]["totals"]["hotel"] for p in result["plans"]} == {"luxury"}


def test_places_and_food_budget_leaves_out_hotel_and_travel(catalog):
    kw = dict(budget=20_000, home_city="islamabad")
    everything = run(catalog, budget_scope="all", **kw)["plans"][0]["plan"]["totals"]
    only = run(catalog, budget_scope="places_food", **kw)["plans"][0]["plan"]["totals"]
    assert only["budget_scope"] == "places_food"
    assert only["counted"] == only["total"]
    assert only["not_included"] == {"stay": only["stay"], "travel_to_city": only["travel_to_city"]}
    assert only["total"] == only["entries"] + only["transport"] + only["jeep"] + only["meals"]
    assert only["left"] == only["budget"] - only["total"]
    assert only["within"] and not everything["within"]


def test_per_day_costs_add_up(catalog):
    for plan in run(catalog, home_city="islamabad")["plans"]:
        t = plan["plan"]["totals"]
        assert len(t["per_day"]) == 3
        assert sum(d["total"] for d in t["per_day"]) == t["total"] - t["travel_to_city"]
        assert t["per_day"][-1]["stay"] == 0  # no hotel after the last day


def test_no_stay_has_no_hotel_cost_per_day(catalog):
    t = run(catalog, needs=["no_stay"])["plans"][0]["plan"]["totals"]
    assert all(d["stay"] == 0 for d in t["per_day"])


def test_days_start_and_end_at_the_hotel(catalog):
    for plan in run(catalog, **GULBERG)["plans"]:
        for day in plan["plan"]["days"]:
            items = day["items"]
            assert items[0]["kind"] == "start" and items[0]["title"] == "Gulberg"
            first = stops(day)[0]
            assert first["leg"]["km"] > 0  # travel from the hotel is shown
            if items[-1]["kind"] == "return":
                assert items[-1]["title"] == "Back to Gulberg" and items[-1]["leg"]["minutes"] > 0


def test_nearest_stop_first_from_the_hotel(catalog):
    from app.services.geo import haversine_km

    for day in run(catalog, pace="relaxed", **GULBERG)["plans"][0]["plan"]["days"]:
        same_bucket = [s for s in stops(day) if s["bucket"] == stops(day)[0]["bucket"]]
        dist = [haversine_km(31.51, 74.34, s["lat"], s["lon"]) for s in same_bucket]
        assert dist[0] == min(dist)


def test_stay_outside_the_city_is_ignored(catalog):
    day = run(catalog, stay_name="Karachi hotel", stay_lat=24.86, stay_lon=67.0)["plans"][0]["plan"]["days"][0]
    assert day["items"][0]["kind"] != "start"


def test_current_location_starts_day_one_only(catalog):
    days = run(catalog, current_lat=31.52, current_lon=74.35)["plans"][0]["plan"]["days"]
    assert days[0]["items"][0]["kind"] == "start" and days[0]["items"][0]["title"] == "Your location"
    assert all(d["items"][0].get("title") != "Your location" for d in days[1:])
    for previous, day in zip(days, days[1:], strict=False):
        last = next(i for i in reversed(previous["items"]) if i["kind"] == "stop")
        start = day["items"][0]
        assert day["linked_origin"]
        assert start["kind"] == "start"
        assert (start["lat"], start["lon"]) == (last["lat"], last["lon"])
        assert day["route_url"].startswith("https://www.google.com/maps/dir")


def test_current_location_in_another_city_is_not_a_start(catalog):
    days = run(catalog, current_lat=33.69, current_lon=73.05)["plans"][0]["plan"]["days"]
    assert days[0]["items"][0]["kind"] != "start"


def test_rainy_day_prefers_indoor_places(catalog, monkeypatch):
    def forecast(city_id, lat, lon, start, days):
        out = [weather.seasonal_day(city_id, start + dt.timedelta(days=i)) for i in range(days)]
        for d in out:
            d.update(rainy=False, rain_pct=0)
        out[1].update(rainy=True, rain_pct=90, icon="rain", text="Rain")
        return {"days": out, "source": "forecast"}

    monkeypatch.setattr(weather_agent, "get_forecast", forecast)
    days = run(catalog, budget=300_000)["plans"][0]["plan"]["days"]
    wet = sum(s["outdoor"] for s in stops(days[1])) / max(1, len(stops(days[1])))
    dry = sum(s["outdoor"] for d in (days[0], days[2]) for s in stops(d)) / max(
        1, sum(len(stops(d)) for d in (days[0], days[2]))
    )
    assert wet <= dry


@pytest.mark.parametrize("days", [1, 7])
def test_one_day_and_longest_trip(catalog, days):
    result = run(catalog, days=days, budget=60_000 * days)
    for plan in result["plans"]:
        assert len(plan["plan"]["days"]) == days
        assert all(stops(d) for d in plan["plan"]["days"])


def test_ten_days_is_refused():
    with pytest.raises(ValueError):
        TripPreferences(city="lahore", days=10)


@pytest.mark.parametrize("budget", [-1, -50_000])
def test_negative_budget_is_refused(budget):
    with pytest.raises(ValueError):
        TripPreferences(city="lahore", budget=budget)


def test_zero_budget_still_gives_plans_marked_over(catalog):
    for plan in run(catalog, budget=0)["plans"]:
        assert plan["plan"]["totals"]["within"] is False
        assert all(stops(d) for d in plan["plan"]["days"])  # at least one place a day


def test_very_large_budget(catalog):
    result = run(catalog, budget=50_000_000)
    for plan in result["plans"]:
        t = plan["plan"]["totals"]
        assert t["within"] and t["left"] > 0


def test_totals_without_new_fields_still_work(catalog):
    # plans saved before these fields existed
    prefs = {
        "city": catalog.cities["lahore"],
        "city_id": "lahore",
        "size": 2,
        "days": 1,
        "needs": set(),
        "budget": 10_000,
    }
    t = trip_totals([{"day": 1, "items": []}], prefs, "budget")
    assert t["budget_scope"] == "all" and t["counted"] == t["total"]
