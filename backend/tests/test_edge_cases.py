"""Edge cases: city without places, weather API down, closed places, places far apart."""

import copy
import datetime as dt

import pytest
import requests

from app.agents.base import hm_to_min
from app.agents.intake.conversation import handle_turn
from app.agents.orchestrator import Orchestrator
from app.agents.scheduling import DAY_LIMIT
from app.core.config import get_settings
from app.schemas.preferences import TripPreferences
from app.services import weather
from app.services.llm import NoLLM

START = dt.date.today() + dt.timedelta(days=3)
TODAY = dt.date(2026, 10, 13)


def empty_city(catalog):
    cat = copy.deepcopy(catalog)
    cat.pois_by_city["kalam"] = []
    return cat


def prefs(**kw):
    base = dict(city="lahore", days=2, start_date=START, group_type="couple", budget=150_000, interests_answered=True)
    return TripPreferences(**{**base, **kw})


def test_chat_city_without_places(catalog):
    t = handle_turn(TripPreferences(), "city", empty_city(catalog), TODAY, NoLLM(), text="Kalam")
    assert t.reply.startswith("Sorry, I do not have places for Kalam yet.")
    assert t.awaiting == "city" and "Kalam" not in t.suggestions and t.preferences.city is None


def test_planner_city_without_places(catalog):
    with pytest.raises(ValueError, match="no places for Kalam"):
        Orchestrator().run(prefs(city="kalam"), empty_city(catalog))


def test_weather_api_timeout_uses_seasonal(monkeypatch):
    monkeypatch.setattr(get_settings(), "live_weather", True)
    weather._CACHE.clear()

    def timeout(*a, **k):
        raise requests.Timeout("slow")

    monkeypatch.setattr(weather.requests, "get", timeout)
    fc = weather.get_forecast("lahore", 31.5, 74.3, dt.date.today() + dt.timedelta(days=2), 3)
    assert fc["source"] == "seasonal" and len(fc["days"]) == 3


def test_closed_place_is_never_scheduled(catalog):
    cat = copy.deepcopy(catalog)
    fort = next(p for p in cat.pois("lahore") if p["id"] == "lhr_fort")
    fort.update(open="10:00", close="10:30", priority=3)  # shorter than the visit
    result = Orchestrator().run(prefs(interests=["history"]), cat)
    for plan in result["plans"]:
        ids = [s["id"] for d in plan["plan"]["days"] for s in d["items"] if s["kind"] == "stop"]
        assert "lhr_fort" not in ids


def test_places_far_apart_still_end_in_time(catalog):
    cat = copy.deepcopy(catalog)
    for i, p in enumerate(cat.pois("lahore")):
        p["lon"] += (i % 4) * 0.25  # spread places ~25-75 km apart
    result = Orchestrator().run(prefs(pace="packed"), cat)
    for plan in result["plans"]:
        for d in plan["plan"]["days"]:
            assert all(hm_to_min(i["end"]) <= DAY_LIMIT for i in d["items"] if i.get("end"))
            legs = [s["leg"]["km"] for s in d["items"] if s["kind"] == "stop" and s.get("leg")]
            assert all(km < 200 for km in legs)
