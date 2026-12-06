"""Directions per day (code) and the plan overview (Ollama, with a template fallback)."""

import datetime as dt

from app.api.deps import llm
from app.core.config import get_settings
from app.main import app
from app.services import plan_text
from app.services.llm import FakeLLM, NoLLM

START = dt.date.today() + dt.timedelta(days=40)
API = "/api/v1"


def stop(name, km=None, minutes=None):
    return {"kind": "stop", "name": name, "leg": {"km": km, "minutes": minutes} if km else None}


DAY = {
    "items": [
        {"kind": "start", "title": "Gulberg"},
        stop("Lahore Fort", 6.2, 22),
        {"kind": "break", "title": "Lunch"},
        stop("Badshahi Mosque", 0.6, 8),
        {"kind": "return", "title": "Back to Gulberg", "leg": {"km": 6.5, "minutes": 75}},
    ]
}


def test_directions_from_hotel():
    assert plan_text.directions(DAY) == (
        "Start at Gulberg, then Lahore Fort (6.2 km, 22 min), then Badshahi Mosque (0.6 km, 8 min), "
        "then back to Gulberg (6.5 km, 1 h 15 min)."
    )


def test_directions_without_start_point():
    day = {"items": [stop("Clifton Beach"), stop("Mohatta Palace", 2.0, 9)]}
    assert plan_text.directions(day) == "Start at Clifton Beach, then Mohatta Palace (2 km, 9 min)."


def test_directions_with_travel_between_cities():
    day = {
        "items": [
            {"kind": "travel", "title": "Lahore to Islamabad", "leg": {"km": 291, "minutes": 240}},
            stop("Faisal Mosque", 4.0, 12),
        ]
    }
    assert plan_text.directions(day).startswith("Travel Lahore to Islamabad (291 km, 4 h), then Faisal Mosque")


def test_empty_day():
    assert plan_text.directions({"items": []}) == ""


def test_overview_from_llm():
    llm = FakeLLM(text="A relaxed trip through Lahore Fort and the old city.")
    assert plan_text.overview("Lahore", [DAY], llm) == "A relaxed trip through Lahore Fort and the old city."
    assert "Lahore Fort" in llm.calls[0]


def test_overview_with_numbers_is_rejected():
    text = plan_text.overview("Lahore", [DAY], FakeLLM(text="Spend Rs 5,000 at Lahore Fort."))
    assert text == "Lahore: Lahore Fort, Badshahi Mosque."


def test_overview_without_llm_uses_template():
    assert plan_text.overview("Lahore", [DAY], NoLLM()) == "Lahore: Lahore Fort, Badshahi Mosque."
    assert plan_text.overview("Lahore", [DAY], None) == "Lahore: Lahore Fort, Badshahi Mosque."


def test_overview_too_long_is_rejected():
    assert plan_text.overview("Lahore", [DAY], FakeLLM(text="word " * 200)).startswith("Lahore:")


def test_generate_has_directions_and_overview(client, auth):
    prefs = {"city": "lahore", "days": 2, "start_date": START.isoformat(), "group_type": "couple", "budget": 120000}
    plan = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs}).json()["itineraries"][
        0
    ]["plan"]
    assert plan["overview"].startswith("Lahore:")
    assert all(d["directions"].startswith("Start at") for d in plan["days"])


def test_generate_can_skip_model_overviews(client, auth, monkeypatch):
    model = FakeLLM(text="Explore Lahore Fort and the old city.")
    monkeypatch.setitem(app.dependency_overrides, llm, lambda: model)
    monkeypatch.setattr(get_settings(), "llm_plan_overviews", False)
    prefs = {"city": "lahore", "days": 2, "start_date": START.isoformat(), "group_type": "couple", "budget": 120000}

    response = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})

    assert response.status_code == 200, response.text
    assert len(response.json()["itineraries"]) == 3
    assert all(row["plan"]["overview"].startswith("Lahore:") for row in response.json()["itineraries"])
    assert not model.calls
