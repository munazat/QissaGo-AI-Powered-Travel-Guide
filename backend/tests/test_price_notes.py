"""A4: the "Prices" note. Fuel and entry fees show their checked date; hotel and food use "~"."""

import datetime as dt

from app.agents.orchestrator import Orchestrator
from app.core.config import get_settings
from app.schemas.preferences import TripPreferences
from app.services import price_notes

START = dt.date.today() + dt.timedelta(days=30)


def plan(catalog, **kw):
    base = dict(
        city="lahore",
        days=2,
        start_date=START,
        group_type="couple",
        group_size=2,
        budget=300_000,
        interests_answered=True,
    )
    return Orchestrator().run(TripPreferences(**{**base, **kw}), catalog)["plans"][0]["plan"]


def texts(p):
    return {n["kind"]: n["text"] for n in p["price_notes"]}


def test_notes_for_a_car_trip(catalog, monkeypatch):
    monkeypatch.setattr(get_settings(), "petrol_checked_on", "")
    n = texts(plan(catalog, home_city="islamabad", travel_mode="car"))
    assert n["fuel"].startswith("Fuel: petrol, Rs 315.00 per litre at 12 km per litre, price date not set")
    assert n["hotel"].startswith("Hotels: ~Rs ") and "checked" not in n["hotel"]
    assert n["food"] == "Food: ~Rs 1,750 per person a day."
    assert n["estimate"] == "Hotel and food prices are estimates."


def test_fuel_date_when_the_team_sets_it(catalog, monkeypatch):
    monkeypatch.setattr(get_settings(), "petrol_checked_on", "2026-11-16")
    n = texts(plan(catalog, home_city="islamabad", travel_mode="car"))
    assert "price checked on 2026-11-16" in n["fuel"]


def test_fuel_left_out_is_said(catalog):
    n = texts(plan(catalog, home_city="islamabad", travel_mode="car", include_fuel=False))
    assert n["fuel"].endswith("not in the total.")


def test_no_fuel_line_without_a_car(catalog):
    assert "fuel" not in texts(plan(catalog))


def test_no_hotel_line_without_a_stay(catalog):
    assert "hotel" not in texts(plan(catalog, days=1))


def test_entry_fee_dates():
    paid = {"kind": "stop", "cost_pp": 500}
    days = lambda *stops: {"days": [{"items": list(stops)}], "totals": {}}  # noqa: E731
    city = {"meal_pp_day": 1000}

    def entry(*stops):
        return next(n["text"] for n in price_notes.notes(days(*stops), city) if n["kind"] == "entry")

    assert entry({**paid, "checked_on": "2026-10-15"}) == "Entry fees: checked on 2026-10-15."
    assert entry({**paid, "checked_on": "2026-10-15"}, {**paid, "checked_on": "2026-11-01"}) == (
        "Entry fees: checked on 2026-10-15 to 2026-11-01."
    )
    assert entry({**paid, "checked_on": "2026-10-15"}, paid).endswith("(not recorded for some places).")
    assert entry(paid) == "Entry fees: check date not recorded."
    assert entry({"kind": "stop", "cost_pp": 0}) == "Entry fees: the places in this plan are free."


def test_catalog_has_the_checked_date(catalog):
    assert any(p["checked_on"] for p in catalog.pois("lahore"))
