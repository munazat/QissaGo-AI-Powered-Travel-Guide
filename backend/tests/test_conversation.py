"""Conversation manager + clarification handler."""

import datetime as dt

import pytest

from app.agents.intake.conversation import greeting, handle_turn
from app.schemas.preferences import TripPreferences
from app.services.llm import NoLLM

TODAY = dt.date(2026, 10, 13)
# answers to the trip-detail questions asked before confirming
START = ["Already there", "Only this city"]  # asked right after the city
STAY = ["Recommend for me", "Budget", "Everything", "Include food", "Public transport"]  # asked before the budget
DETAILS = [*START, *STAY, "Anything"]


def chat(catalog, messages, prefs=None, awaiting="city"):
    prefs = prefs or TripPreferences()
    turn = None
    for m in messages:
        turn = handle_turn(prefs, awaiting, catalog, TODAY, NoLLM(), text=m)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def test_greeting_offers_cities(catalog):
    t = greeting("Dania Khan", catalog)
    assert t.reply.startswith("Hi Dania")
    assert set(t.suggestions) == {c["name"] for c in catalog.cities.values()}
    assert {"Hunza", "Skardu", "Kalam"} <= set(t.suggestions)


def test_asks_for_missing_fields_in_order(catalog):
    steps = [
        ("Lahore", "start"),  # where the trip starts comes right after the city
        ("Already there", "more_cities"),
        ("Only Lahore", "days"),
        ("3 days", "start_date"),
        ("tomorrow", "group_type"),
        ("Family", "group_size"),
        ("5 people", "stay"),  # hotel and what the budget covers come before the budget
        ("Recommend for me", "hotel_tier"),
        ("Budget", "include_stay"),  # hotels in the cost replaces what the budget covers
        ("Everything", "include_food"),
        ("Include food", "travel_mode"),
        ("Public transport", "budget"),
        ("100k", "interests"),
        ("Anything", "food_pref"),
    ]
    sent = []
    for text, expected in steps:
        sent.append(text)
        t = chat(catalog, sent)
        assert t.awaiting == expected, (text, t.reply)
    assert len(chat(catalog, sent[:12]).suggestions) == 3  # budget suggestions
    t = chat(catalog, [*sent, "Anything"])
    assert t.ready and t.awaiting == "confirm"


def test_one_long_message_then_confirm(catalog):
    t = chat(
        catalog, ["3 days in Karachi from 20 dec with my wife, budget 60k, food and nature", *DETAILS, "Create plans"]
    )
    assert t.ready and t.action == "generate"
    assert t.preferences.city == "karachi" and t.preferences.group_size == 2


def test_budget_too_low_is_questioned(catalog):
    t = chat(catalog, ["Lahore, 4 days from tomorrow, family of 6, budget 5000"])
    assert t.awaiting == "budget" and "minimum" in t.reply
    assert t.preferences.budget is None


def test_past_date_is_questioned(catalog):
    prefs = TripPreferences(city="lahore", days=2)
    t = handle_turn(prefs, "start_date", catalog, TODAY, NoLLM(), text="2026-01-01")
    assert "already passed" in t.reply and t.preferences.start_date is None


def test_unknown_city(catalog):
    t = chat(catalog, ["I want to go to Quetta"])
    assert "Lahore" in t.reply and t.awaiting == "city"


@pytest.mark.parametrize(
    "text,city",
    [
        ("3 days in Hunza", "hunza"),
        ("trip to karimabad", "hunza"),
        ("going to skardo", "skardu"),
        ("Mingora for the weekend", "swat"),
        ("malam jabba", "swat"),
        ("Kalam valley", "kalam"),
        ("ushu forest and mahodand", "kalam"),
        ("peshawer food", "peshawar"),
        ("multaan shrines", "multan"),
        ("muree in winter", "murree"),
        ("bhawalpur palaces", "bahawalpur"),
    ],
)
def test_new_cities_and_spellings(catalog, text, city):
    assert chat(catalog, [text]).preferences.city == city


def test_home_city_foreign_and_car(catalog):
    t = chat(catalog, ["We are foreigners driving from Lahore to Hunza for 4 days by car"])
    p = t.preferences
    assert p.city == "hunza" and p.home_city == "lahore"
    assert p.traveller_type == "foreign" and p.travel_mode == "car"
    assert "travelling from Lahore" in t.reply


def test_from_city_is_not_the_destination(catalog):
    p = chat(catalog, ["from Karachi to Skardu"]).preferences
    assert p.city == "skardu" and p.home_city == "karachi"


def test_button_patch_and_text_share_one_state(catalog):
    prefs = TripPreferences()
    t = handle_turn(prefs, "city", catalog, TODAY, NoLLM(), patch={"city": "islamabad", "days": 2})
    t = handle_turn(t.preferences, t.awaiting, catalog, TODAY, NoLLM(), text="next saturday, solo, 30k")
    assert t.preferences.city == "islamabad" and t.preferences.group_type == "solo"
    assert t.awaiting == "start"


def test_change_request(catalog):
    t = chat(catalog, ["3 days in Lahore from tomorrow solo 50k anything", "change budget"])
    assert t.awaiting == "budget" and t.reply.startswith("What is your total budget")


def test_gibberish_gets_the_question_again(catalog):
    t = chat(catalog, ["Lahore", "Already there", "Only Lahore", "asdfgh"])
    assert t.reply.startswith("Sorry") and t.awaiting == "days"
