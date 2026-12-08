"""What the plan total includes (A1-A3, A6), fuel prices from the settings (A2) and the own-car
rate inside the city (A8). Bug: Bahawalpur, 1 day, Rs 5,000, own car from Islamabad gave a total of
Rs 42,650 but "left over Rs 3,650", and only one place."""

import datetime as dt

import pytest

from app.agents import budget, costs
from app.agents.orchestrator import Orchestrator
from app.core.config import get_settings
from app.schemas.preferences import TripPreferences

START = dt.date.today() + dt.timedelta(days=30)


def bwp(**kw):
    base = dict(
        city="bahawalpur",
        days=1,
        start_date=START,
        group_type="solo",
        group_size=1,
        budget=5000,
        interests_answered=True,
        home_city="islamabad",
        travel_mode="car",
    )
    return TripPreferences(**{**base, **kw})


def best(catalog, prefs):
    return Orchestrator().run(prefs, catalog)["plans"][0]["plan"]


def stops(plan):
    return [i for d in plan["days"] for i in d["items"] if i["kind"] == "stop"]


# ------------------------------------------------------------------ fuel settings
def test_fuel_prices_come_from_settings(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "petrol_pkr_per_litre", 300.0)
    monkeypatch.setattr(s, "diesel_pkr_per_litre", 330.0)
    monkeypatch.setattr(s, "diesel_checked_on", "2026-11-16")
    monkeypatch.setattr(s, "car_km_per_litre", 10.0)
    assert costs.car_pkr_per_km("petrol") == 30
    assert costs.car_pkr_per_km("diesel") == 33
    assert costs.fuel("diesel")["checked_on"] == "2026-11-16"
    assert costs.travel_to_city("lahore", "islamabad", 1, "car", fuel_type="diesel") == round(2 * 291 * 33, -2)


def test_unset_diesel_price_says_so(monkeypatch):
    monkeypatch.setattr(get_settings(), "diesel_pkr_per_litre", None)
    f = costs.fuel("diesel")
    assert f["per_litre"] == get_settings().petrol_pkr_per_litre
    assert f["note"] == "diesel price not set, petrol price used"


def test_no_invented_price_date(monkeypatch):
    monkeypatch.setattr(get_settings(), "petrol_checked_on", "")
    assert costs.fuel("petrol")["checked_on"] == ""  # shown as "price date not set"


def test_own_car_inside_the_city_costs_fuel_not_taxi_fare(catalog):
    city = catalog.cities["bahawalpur"]
    assert costs.local_rate(city, "car") == round(costs.car_pkr_per_km())
    assert costs.local_rate(city, "car", fuel_counted=False) == 0
    assert costs.local_rate(city, "bus") == city["transport_per_km"]


# ------------------------------------------------------------------ what the total includes
def test_counts_flags():
    assert budget.counts_stay({}) and budget.counts_travel({})
    assert not budget.counts_stay({"include_stay": False})
    assert not budget.counts_stay({"budget_scope": "places_food"})
    assert not budget.counts_travel({"include_travel": False})
    assert not budget.counts_travel({"travel_mode": "car", "include_fuel": False})
    assert budget.counts_travel({"travel_mode": "bus", "include_fuel": False})  # fuel only matters by car


def test_total_left_and_budget_agree(catalog):
    for prefs in (bwp(), bwp(include_fuel=False), bwp(budget_scope="places_food"), bwp(include_stay=False, days=2)):
        t = best(catalog, prefs)["totals"]
        parts = ("entries", "transport", "jeep", "meals", "stay", "travel_to_city")
        counted = sum(t[k] for k in parts if k not in t["not_included"])
        assert t["total"] == counted == t["counted"]
        assert t["left"] == t["budget"] - t["total"]
        assert t["within"] == (t["total"] <= t["budget"])


def test_fuel_left_out(catalog):
    t = best(catalog, bwp(include_fuel=False))["totals"]
    assert t["not_included"]["travel_to_city"] == t["travel_to_city"] > 30_000
    assert t["total"] < 5000 and t["within"]


def test_only_inside_the_city_has_no_travel(catalog):
    plan = best(catalog, bwp(include_travel=False))
    assert plan["totals"]["travel_to_city"] == 0 and plan["totals"]["travel_label"] == ""
    assert plan["totals"]["home_city"] == ""


def test_stay_left_out(catalog):
    prefs = bwp(days=2, budget=60_000, include_travel=False, include_stay=False)
    t = best(catalog, prefs)["totals"]
    assert t["stay"] > 0 and t["not_included"] == {"stay": t["stay"]}
    assert all(row["stay"] == 0 for row in t["per_day"])


def test_travel_label_and_bus_option(catalog):
    t = best(catalog, bwp(budget=100_000))["totals"]
    assert t["travel_label"] == "Fuel, Islamabad to Bahawalpur and back (1,244 km)"
    assert 0 < t["bus_option"] < t["travel_to_city"]
    assert t["fuel"]["type"] == "petrol" and t["fuel"]["counted"]
    bus = best(catalog, bwp(budget=100_000, travel_mode="bus"))["totals"]
    assert bus["bus_option"] == 0 and bus["fuel"] == {}


def test_short_trip_offers_no_bus():
    prefs = {
        "home_city": "islamabad",
        "city_id": "murree",
        "size": 1,
        "travel_mode": "car",
        "city": {"transport_per_km": 1},
    }
    assert budget.bus_option(prefs) == 0


# ------------------------------------------------------------------ the Bahawalpur bug
def test_bahawalpur_inside_the_city_fits_several_places(catalog):
    plan = best(catalog, bwp(include_travel=False))
    assert len(stops(plan)) >= 2  # used to be one place: each stop was charged Rs 1,500 of taxi fares


def test_bahawalpur_with_the_drive_is_limited_by_time_not_money(catalog):
    plan = best(catalog, bwp(include_fuel=False))
    assert all(s["start"] >= "14:30" for s in stops(plan))  # after the 7.5 h drive from 07:00
    assert all(s["end"] <= "15:30" for s in stops(plan))  # back on the road to be home by 23:00


def test_minimum_uses_the_same_lines(catalog):
    city = catalog.cities["bahawalpur"]
    full = costs.minimum_trip_cost(city, 1, 1, home_id="islamabad", mode="car")
    no_fuel = costs.minimum_trip_cost(city, 1, 1, home_id="islamabad", mode="car", count_travel=False)
    assert full - no_fuel == costs.travel_to_city("islamabad", "bahawalpur", 1, "car") + (
        costs.KM_PER_DAY_FLOOR * costs.local_rate(city, "car")
    )


@pytest.mark.parametrize("fuel_type", ["petrol", "diesel"])
def test_fuel_type_reaches_the_totals(catalog, fuel_type):
    t = best(catalog, bwp(budget=100_000, fuel_type=fuel_type))["totals"]
    assert t["fuel"]["type"] == fuel_type
