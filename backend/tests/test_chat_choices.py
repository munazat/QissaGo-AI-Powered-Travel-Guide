"""Chat questions about what the plan includes: the trip from the home city (A1), fuel type and
fuel cost (A2), hotels in the cost (A3), long drives on one-day trips (A5), a budget too small
for the trip there (A6a), several details in one message (A9), recommendations (A11) and
starting a new chat after a plan (A10)."""

import datetime as dt

import pytest

from app.agents.intake import details
from app.agents.intake.clarifier import floor
from app.agents.intake.conversation import handle_turn, recommend, wants_new_plan
from app.agents.intake.extractor import extract_rules
from app.schemas.preferences import TripPreferences
from app.services.llm import NoLLM

TODAY = dt.date(2026, 10, 13)
API = "/api/v1"


def base(**kw):
    p = dict(
        city="bahawalpur",
        days=2,
        start_date=TODAY + dt.timedelta(days=5),
        group_type="solo",
        group_size=1,
        interests_answered=True,
        more_answered=True,
        home_city="islamabad",
        start_answered=True,
        include_food=True,
    )
    return TripPreferences(**{**p, **kw})


def say(catalog, prefs, awaiting, *texts):
    turn = None
    for text in texts:
        turn = handle_turn(prefs, awaiting, catalog, TODAY, NoLLM(), text=text)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def ask_next(catalog, prefs):
    return handle_turn(prefs, "interests", catalog, TODAY, NoLLM(), patch={"pace": "balanced"})


# ------------------------------------------------------------------ A1 trip from the home city
def test_asks_once_about_the_trip_there(catalog):
    t = ask_next(catalog, base())
    assert t.awaiting == "include_travel"
    assert "from Islamabad to Bahawalpur" in t.reply and "only places inside Bahawalpur" in t.reply
    assert t.suggestions == ["Include the trip", "Only inside Bahawalpur"]


def test_only_inside_leaves_out_the_trip(catalog):
    t = say(catalog, base(), "include_travel", "Only inside Bahawalpur")
    assert t.preferences.include_travel is False and t.awaiting != "include_travel"
    assert floor(t.preferences, catalog) == floor(base(home_city=None), catalog)


def test_no_trip_question_without_a_home_city(catalog):
    t = ask_next(catalog, base(home_city=None))
    assert t.awaiting != "include_travel"


# ------------------------------------------------------------------ A2 fuel
def test_own_car_asks_fuel_type_then_fuel_cost(catalog):
    p = base(include_travel=True, stay_answered=True, hotel_tier="budget", include_stay=True)
    t = say(catalog, p, "travel_mode", "Own car")
    assert t.awaiting == "fuel_type" and t.suggestions == ["Petrol", "Diesel"]
    t = say(catalog, t.preferences, "fuel_type", "Diesel")
    assert t.preferences.fuel_type == "diesel" and t.awaiting == "include_fuel"
    assert t.reply.endswith("You are travelling from Islamabad to Bahawalpur. Should I include the fuel cost?")
    t = say(catalog, t.preferences, "include_fuel", "No")
    assert t.preferences.include_fuel is False and t.awaiting == "budget"


def test_no_fuel_questions_by_bus(catalog):
    p = base(include_travel=True, stay_answered=True, hotel_tier="budget", include_stay=True)
    t = say(catalog, p, "travel_mode", "Public transport")
    assert t.awaiting == "budget"


def test_leaving_out_fuel_lowers_the_minimum(catalog):
    p = base(include_travel=True, travel_mode="car", travel_mode_answered=True)
    without = p.model_copy(update={"include_fuel": False})
    assert floor(without, catalog) < floor(p, catalog)


# ------------------------------------------------------------------ A3 hotels in the cost
def test_asks_about_hotels_in_the_cost(catalog):
    p = base(include_travel=True, stay_answered=True, hotel_tier="mid")
    t = ask_next(catalog, p)
    assert t.awaiting == "include_stay"
    assert t.reply.endswith("Do you want hotels and night stays included in the cost?")


def test_no_hotels_in_the_cost(catalog):
    p = base(include_travel=True, stay_answered=True, hotel_tier="mid")
    t = say(catalog, p, "include_stay", "No")
    assert t.preferences.include_stay is False and t.preferences.budget_scope == "all"
    assert floor(t.preferences, catalog) < floor(p, catalog)


# ------------------------------------------------------------------ A5 long drive
def test_long_one_day_drive_is_questioned(catalog):
    t = ask_next(catalog, base(days=1, include_travel=True))
    assert t.awaiting == "long_drive"
    assert "hours each way" in t.reply
    assert t.suggestions == ["Add a day", "Only inside Bahawalpur", "Continue anyway"]


def test_long_drive_answers(catalog):
    p = base(days=1, include_travel=True)
    assert say(catalog, p, "long_drive", "Add a day").preferences.days == 2
    assert say(catalog, p, "long_drive", "Only inside Bahawalpur").preferences.include_travel is False
    t = say(catalog, p, "long_drive", "Continue anyway")
    assert t.preferences.trip_ok and t.awaiting != "long_drive"


def test_short_drive_is_not_questioned(catalog):
    p = base(city="murree", home_city="islamabad", days=1, include_travel=True)
    assert 0 < details.drive_hours(p) * 2 <= details.LONG_DRIVE_HOURS and not details.long_drive(p)
    assert details.long_drive(base(days=1, include_travel=True))
    assert not details.long_drive(base(days=1, include_travel=False))
    assert not details.long_drive(base(days=2, include_travel=True))


# ------------------------------------------------------------------ A6a budget too small for the trip there
def test_small_budget_names_the_trip_cost_and_the_ways_out(catalog):
    p = base(
        include_travel=True,
        stay_answered=True,
        hotel_tier="budget",
        include_stay=True,
        travel_mode="car",
        travel_mode_answered=True,
        fuel_type="petrol",
    )
    t = say(catalog, p, "budget", "20000")
    assert t.awaiting == "travel_budget"
    assert "You are travelling from Islamabad to Bahawalpur. Fuel there and back is about Rs " in t.reply
    assert "at least Rs" in t.reply
    assert t.suggestions[0].startswith("Budget Rs")
    assert any(s.startswith("Go by bus") for s in t.suggestions)
    assert "Leave out the fuel" in t.suggestions and t.suggestions[-1] == "Only inside Bahawalpur"
    assert t.preferences.budget == 20000  # kept while the user chooses


def test_ways_out_of_a_small_budget(catalog):
    p = base(
        include_travel=True,
        stay_answered=True,
        hotel_tier="budget",
        include_stay=True,
        travel_mode="car",
        travel_mode_answered=True,
        fuel_type="petrol",
        budget=20000,
    )
    assert say(catalog, p, "travel_budget", "Only inside Bahawalpur").preferences.include_travel is False
    assert say(catalog, p, "travel_budget", "Leave out the fuel").preferences.include_fuel is False
    assert say(catalog, p, "travel_budget", "Go by bus").preferences.travel_mode == "bus"
    assert say(catalog, p, "travel_budget", "Budget Rs 80,000").preferences.budget == 80000


def test_summary_says_what_the_total_includes(catalog):
    p = base(
        include_travel=True,
        stay_answered=True,
        hotel_tier="budget",
        include_stay=False,
        travel_mode="car",
        travel_mode_answered=True,
        fuel_type="diesel",
        include_fuel=True,
        budget=150000,
        food_pref="desi",
    )
    t = ask_next(catalog, p)
    assert t.awaiting == "confirm"
    assert "fuel there and back about Rs" in t.reply and "hotels not in the total" in t.reply
    assert "by bus it would be about Rs" in t.reply


# ------------------------------------------------------------------ A9 several details in one message
def test_reads_several_details_in_one_message(catalog):
    found = extract_rules(
        "2 days in Bahawalpur from Islamabad by car, diesel, 2 people, budget 80k, don't include fuel", catalog, TODAY
    )
    assert found["city"] == "bahawalpur" and found["home_city"] == "islamabad"
    assert found["days"] == 2 and found["budget"] == 80000 and found["group_size"] == 2
    assert found["travel_mode"] == "car" and found["fuel_type"] == "diesel" and found["include_fuel"] is False


def test_reads_only_inside_and_no_hotel_cost(catalog):
    found = extract_rules("only inside the city please, and don't include hotels", catalog, TODAY)
    assert found["include_travel"] is False and found["include_stay"] is False


def test_one_message_fills_the_chat(catalog):
    t = say(
        catalog,
        TripPreferences(),
        "city",
        "3 days in Lahore from Islamabad for 2 people, budget 150k, by car, petrol, include fuel, only inside the city",
    )
    p = t.preferences
    assert p.city == "lahore" and p.home_city == "islamabad" and p.days == 3 and p.group_size == 2
    assert p.include_travel is False and p.travel_mode == "car" and p.fuel_type == "petrol"
    assert t.awaiting not in ("include_travel", "travel_mode", "fuel_type", "include_fuel")


def test_unclear_message_asks_again(catalog):
    t = say(catalog, base(), "include_travel", "hmm")
    assert t.awaiting == "include_travel" and t.reply.startswith("Sorry, I did not catch that.")


# ------------------------------------------------------------------ A11 recommendations
def test_recommends_a_city(catalog):
    t = say(catalog, TripPreferences(), "city", "what do you recommend?")
    assert t.awaiting == "city" and t.reply.startswith("I recommend ")
    assert t.suggestions and t.reply.split(":")[0].removeprefix("I recommend ") == t.suggestions[0]


def test_recommends_a_nearby_city_with_location(catalog):
    p = TripPreferences(current_city="islamabad", current_lat=33.69, current_lon=73.05)
    text, sug = recommend(p, "city", catalog)
    assert "Islamabad" not in sug[0] and text.startswith(f"I recommend {sug[0]}")


def test_recommends_interests_and_days(catalog):
    p = base(city="lahore", interests_answered=False)
    text, sug = recommend(p, "interests", catalog)
    assert text.startswith("In Lahore the most to see is") and sug[-1] == "Anything"
    text, sug = recommend(p, "days", catalog)
    assert "main places in Lahore" in text and sug[0][0].isdigit()


def test_recommends_a_budget(catalog):
    p = base(include_travel=False, stay_answered=True, hotel_tier="budget", include_stay=True, budget=None)
    p.travel_mode_answered = True
    t = say(catalog, p, "budget", "what would you suggest?")
    assert t.awaiting == "budget" and t.reply.startswith("For this trip I suggest about Rs")


def test_any_question_gets_a_suggestion_not_a_failure(catalog):
    p = base(include_travel=True)
    t = say(catalog, p, "include_travel", "not sure, what do you recommend?")
    assert not t.reply.startswith("Sorry") and t.suggestions


# ------------------------------------------------------------------ A10 new chat
def test_new_plan_phrases():
    assert wants_new_plan("I want a new plan for Hunza")
    assert wants_new_plan("plan another trip")
    assert not wants_new_plan("change the budget")
    assert not wants_new_plan(None)


def _chat_to_plan(client, auth):
    sid = client.post(f"{API}/chat/sessions", headers=auth).json()["session_id"]
    return sid


def test_new_plan_after_a_plan_starts_a_new_chat(client, auth, monkeypatch):
    from app.db.models import ChatSession
    from app.db.session import SessionLocal

    sid = _chat_to_plan(client, auth)
    with SessionLocal() as db:
        db.get(ChatSession, sid).status = "planned"
        db.commit()
    t = client.post(f"{API}/chat/sessions/{sid}/messages", headers=auth, json={"text": "I want a new plan for Hunza"})
    body = t.json()
    assert t.status_code == 200 and body["new_chat"] is True and body["session_id"] != sid
    assert body["preferences"]["city"] == "hunza"
    old = client.get(f"{API}/chat/sessions/{sid}", headers=auth).json()
    assert all("Hunza" not in m["content"] for m in old["messages"])


def test_new_plan_words_before_a_plan_stay_in_the_chat(client, auth):
    sid = _chat_to_plan(client, auth)
    body = client.post(f"{API}/chat/sessions/{sid}/messages", headers=auth, json={"text": "new trip to Lahore"}).json()
    assert body["new_chat"] is False and body["session_id"] == sid


def test_history_keeps_the_last_five_chats(client, auth):
    ids = [_chat_to_plan(client, auth) for _ in range(6)]
    listed = client.get(f"{API}/chat/sessions", headers=auth).json()
    assert [c["session_id"] for c in listed] == ids[::-1][:5]
    assert client.get(f"{API}/chat/sessions/{ids[0]}", headers=auth).status_code == 404


def test_history_shows_city_and_date(client, auth):
    sid = _chat_to_plan(client, auth)
    client.post(f"{API}/chat/sessions/{sid}/messages", headers=auth, json={"text": "2 days in Lahore tomorrow"})
    item = client.get(f"{API}/chat/sessions", headers=auth).json()[0]
    assert item["session_id"] == sid and item["city_name"] == "Lahore" and item["start_date"]


def test_opening_a_chat_returns_its_plans(client, auth):
    sid = _chat_to_plan(client, auth)
    prefs = {
        "city": "lahore",
        "days": 1,
        "start_date": (dt.date.today() + dt.timedelta(days=10)).isoformat(),
        "group_type": "solo",
        "group_size": 1,
        "budget": 50000,
        "interests_answered": True,
    }
    from app.db.models import ChatSession
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        db.get(ChatSession, sid).preferences = prefs
        db.commit()
    gen = client.post(f"{API}/itineraries/generate", headers=auth, json={"session_id": sid})
    assert gen.status_code == 200, gen.text
    opened = client.get(f"{API}/chat/sessions/{sid}", headers=auth).json()
    assert len(opened["plans"]) == 3
    assert {p["id"] for p in opened["plans"]} == {p["id"] for p in gen.json()["itineraries"]}


def test_deleted_chat_keeps_saved_plans(client, auth):
    sid = _chat_to_plan(client, auth)
    prefs = {
        "city": "lahore",
        "days": 1,
        "start_date": (dt.date.today() + dt.timedelta(days=10)).isoformat(),
        "group_type": "solo",
        "group_size": 1,
        "budget": 50000,
        "interests_answered": True,
    }
    from app.db.models import ChatSession
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        db.get(ChatSession, sid).preferences = prefs
        db.commit()
    plans = client.post(f"{API}/itineraries/generate", headers=auth, json={"session_id": sid}).json()["itineraries"]
    client.post(f"{API}/itineraries/{plans[0]['id']}/save", headers=auth)
    for _ in range(5):
        _chat_to_plan(client, auth)
    saved = client.get(f"{API}/itineraries", headers=auth).json()
    assert [p["id"] for p in saved] == [plans[0]["id"]]
    assert client.get(f"{API}/itineraries/{plans[1]['id']}", headers=auth).status_code == 404


# ------------------------------------------------------------------ "anything" for interests
def test_anything_for_interests_is_understood(catalog):
    p = base(include_travel=False, interests_answered=False, budget=150000, include_food=True)
    p.stay_answered, p.hotel_tier, p.include_stay, p.travel_mode_answered = True, "mid", True, True
    t = say(catalog, p, "interests", "anything")
    assert t.preferences.interests_answered
    assert not t.reply.startswith("Sorry")


# ------------------------------------------------------------------ food in the cost
def test_asks_about_food_for_every_trip(catalog):
    for p in (base(include_food=None, include_travel=False, days=1), base(include_food=None, include_travel=True)):
        p.stay_answered, p.hotel_tier, p.include_stay = True, "mid", True
        t = ask_next(catalog, p)
        assert t.awaiting == "include_food"
        assert t.reply.endswith("Should food be in the plan and its cost, or only places?")
        assert t.suggestions == ["Include food", "Only places"]


@pytest.mark.parametrize(
    "answer,value",
    [("Only places", False), ("no food", False), ("Include food", True), ("Places and food only", True), ("yes", True)],
)
def test_food_answers(catalog, answer, value):
    t = say(catalog, base(include_food=None), "include_food", answer)
    assert t.preferences.include_food is value


def test_only_places_lowers_the_minimum(catalog):
    p = base(include_travel=False)
    assert floor(p.model_copy(update={"include_food": False}), catalog) < floor(p, catalog)


def test_only_places_from_free_text(catalog):
    assert extract_rules("2 days in Lahore, only places please", catalog, TODAY)["include_food"] is False
    assert extract_rules("don't include food", catalog, TODAY)["include_food"] is False


def test_anything_answers_interests_and_food_in_successive_turns(catalog):
    prefs = base(
        city="lahore",
        days=5,
        budget=255000,
        group_type="friends",
        group_size=4,
        interests_answered=False,
        include_travel=False,
        include_stay=True,
        include_food=True,
        budget_scope="all",
        stay_answered=True,
        hotel_tier="luxury",
        travel_mode="car",
        travel_mode_answered=True,
        fuel_type="petrol",
        include_fuel=True,
    )
    interests = say(catalog, prefs, "interests", "Anything")
    assert interests.preferences.interests_answered and interests.preferences.interests == []
    assert interests.awaiting == "food_pref"
    assert interests.reply == "Any food preference?"
    for reply in ["Anything", "I don't mind", "No preferences", "whatever works"]:
        food = say(catalog, interests.preferences, "food_pref", reply)
        assert food.awaiting == "confirm" and food.ready
        assert food.preferences.food_pref == "anything"
        assert "Rs 315,000" in food.reply
        assert "lower-priced hotel" in food.reply


def test_luxury_conflict_excludes_meals_when_food_is_outside_the_budget(catalog):
    from app.agents.intake.clarifier import summary

    prefs = base(
        city="lahore",
        days=5,
        budget=295000,
        group_type="friends",
        group_size=4,
        hotel_tier="luxury",
        include_stay=True,
        include_travel=False,
        include_food=False,
    )
    reply = summary(prefs, catalog)
    assert "food not in the total" in reply
    assert "lower-priced hotel" not in reply
