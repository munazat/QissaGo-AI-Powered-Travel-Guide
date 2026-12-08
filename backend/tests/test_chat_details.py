"""Chat questions after the main details: start city vs device location, stay, hotel type,
budget scope, travel mode and food. Map search is faked."""

import datetime as dt

import pytest

from app.agents import costs
from app.agents.intake.conversation import handle_turn
from app.schemas.preferences import TripPreferences
from app.services.llm import NoLLM

TODAY = dt.date(2026, 10, 13)
GULBERG = {"name": "Gulberg", "address": "", "lat": 31.51, "lon": 74.34}


def base(**kw):
    p = dict(
        city="lahore",
        days=3,
        start_date=TODAY + dt.timedelta(days=5),
        group_type="couple",
        group_size=2,
        budget=150_000,
        interests_answered=True,
        more_answered=True,
        include_food=True,
    )
    return TripPreferences(**{**p, **kw})


def say(catalog, prefs, awaiting, *texts, geocode=lambda q: GULBERG):
    turn = None
    for text in texts:
        turn = handle_turn(prefs, awaiting, catalog, TODAY, NoLLM(), text=text, geocode=geocode)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def first_question(catalog, prefs):
    return handle_turn(prefs, "interests", catalog, TODAY, NoLLM(), patch={"pace": "balanced"})


def test_location_in_other_city_is_checked(catalog):
    t = first_question(catalog, base(current_city="islamabad"))
    assert t.awaiting == "start"
    assert t.reply.endswith("Your location shows you are in Islamabad. Are you travelling from Islamabad to Lahore?")
    assert t.suggestions == ["Yes", "I am already in Lahore", "From another city"]


def test_yes_uses_location_city(catalog):
    t = say(catalog, base(current_city="islamabad"), "start", "Yes")
    assert t.preferences.home_city == "islamabad" and t.awaiting == "include_travel"


def test_already_in_destination(catalog):
    t = say(catalog, base(current_city="islamabad"), "start", "I am already in Lahore")
    assert t.preferences.home_city is None and t.preferences.start_answered


def test_from_another_city_asks_which(catalog):
    t = say(catalog, base(current_city="islamabad"), "start", "From another city")
    assert t.awaiting == "home_city"
    t = say(catalog, t.preferences, "home_city", "karachii")  # misspelt
    assert t.preferences.home_city == "karachi" and t.awaiting == "include_travel"


def test_naming_a_city_directly(catalog):
    t = say(catalog, base(current_city="islamabad"), "start", "No, from Multan")
    assert t.preferences.home_city == "multan"


def test_unknown_start_city_is_not_counted(catalog):
    t = say(catalog, base(), "home_city", "Sialkot")
    assert t.preferences.home_city is None and "road data" in t.reply


def test_same_city_as_location_skips_the_question(catalog):
    t = first_question(catalog, base(current_city="lahore"))
    assert t.awaiting == "stay" and t.preferences.home_city is None


def test_location_unavailable_asks_start(catalog):
    t = first_question(catalog, base())
    assert t.awaiting == "start" and t.reply.endswith("Where are you starting from?")
    assert t.suggestions[0] == "Already in Lahore"


def test_stay_found_on_map(catalog):
    t = say(catalog, base(start_answered=True), "stay", "Gulberg III")
    p = t.preferences
    assert (p.stay_name, p.stay_lat, p.stay_lon) == ("Gulberg III", 31.51, 74.34)
    assert t.awaiting == "hotel_tier"


def test_stay_not_found_asks_again(catalog):
    t = say(catalog, base(start_answered=True), "stay", "Blue Moon Palace", geocode=lambda q: None)
    assert t.awaiting == "stay" and "could not find" in t.reply
    assert not t.preferences.stay_answered


def test_stay_in_another_city_is_not_accepted(catalog):
    far = {"name": "x", "address": "", "lat": 24.86, "lon": 67.0}
    t = say(catalog, base(start_answered=True), "stay", "Clifton", geocode=lambda q: far)
    assert t.awaiting == "stay"


def test_stay_with_map_offline_keeps_going(catalog):
    def offline(q):
        raise OSError("no internet")

    t = say(catalog, base(start_answered=True), "stay", "Avari Hotel", geocode=offline)
    assert t.preferences.stay_name == "Avari Hotel" and t.preferences.stay_lat is None
    assert t.awaiting == "hotel_tier" and "not available" in t.reply


def test_recommend_hotel(catalog):
    t = say(catalog, base(start_answered=True), "stay", "Recommend for me")
    assert t.preferences.stay_answered and t.awaiting == "hotel_tier"


def test_no_hotel_skips_hotel_type(catalog):
    t = say(catalog, base(start_answered=True), "stay", "We will stay with relatives")
    assert "no_stay" in t.preferences.needs and t.awaiting == "budget_scope"


def test_day_trip_has_no_hotel_questions(catalog):
    t = first_question(catalog, base(days=1, start_answered=True))
    assert t.awaiting == "budget_scope"


@pytest.mark.parametrize(
    "awaiting,text,field,value",
    [
        ("hotel_tier", "something cheap", "hotel_tier", "budget"),
        ("hotel_tier", "5 star please", "hotel_tier", "luxury"),
        ("hotel_tier", "you choose", "hotel_tier", "mid"),
        ("budget_scope", "Places and food only", "budget_scope", "places_food"),
        ("budget_scope", "everything", "budget_scope", "all"),
        ("travel_mode", "careem", "travel_mode", "taxi"),
        ("travel_mode", "our own car", "travel_mode", "car"),
        ("travel_mode", "metro bus", "travel_mode", "bus"),
        ("food_pref", "veg only", "food_pref", "vegetarian"),
        ("food_pref", "bbq and karahi", "food_pref", "desi"),
        ("food_pref", "no preference", "food_pref", "anything"),
        ("food_pref", "I like Chinese food", "food_pref", "chinese"),
        ("food_pref", "I’d love Japanese food", "food_pref", "japanese"),
        ("food_pref", "We would prefer Lebanese cuisine", "food_pref", "lebanese"),
        ("food_pref", "Can we have Thai food?", "food_pref", "thai"),
        ("food_pref", "Mediterranean cuisine", "food_pref", "mediterranean"),
    ],
)
def test_detail_answers(catalog, awaiting, text, field, value):
    prefs = base(start_answered=True, stay_answered=True)
    t = say(catalog, prefs, awaiting, text)
    assert getattr(t.preferences, field) == value


@pytest.mark.parametrize("text", ["hmm", "?", "blue"])
def test_vague_answer_repeats_question(catalog, text):
    t = say(catalog, base(start_answered=True, stay_answered=True), "hotel_tier", text)
    assert t.awaiting == "hotel_tier" and "did not catch" in t.reply


def test_empty_message_keeps_question(catalog):
    t = handle_turn(base(start_answered=True), "stay", catalog, TODAY, NoLLM(), text="   ")
    assert t.awaiting == "stay"


def test_all_details_then_summary(catalog):
    t = say(
        catalog,
        base(current_city="islamabad"),
        "start",
        "Yes",
        "Include the trip",
        "Gulberg",
        "Luxury",
        "No",
        "Taxi",
        "Desi",
    )
    assert t.ready and t.awaiting == "confirm"
    for part in ("from Islamabad", "staying at Gulberg", "hotels not in the total", "taxi", "desi food"):
        assert part in t.reply


def test_new_city_resets_stay_and_start(catalog):
    prefs = base(start_answered=True, stay_answered=True, stay_name="Gulberg", stay_lat=31.51, stay_lon=74.34)
    t = say(catalog, prefs, "hotel_tier", "actually make it Karachi")
    p = t.preferences
    assert p.city == "karachi" and p.stay_name is None and not p.stay_answered and not p.start_answered


def test_places_and_food_scope_lowers_the_minimum(catalog):
    lahore = catalog.cities["lahore"]
    full = costs.minimum_trip_cost(lahore, 3, 2, False, "karachi", "bus", "all")
    only = costs.minimum_trip_cost(lahore, 3, 2, False, "karachi", "bus", "places_food")
    assert only < full


def test_location_patch_from_the_app(catalog):
    t = handle_turn(
        base(), "interests", catalog, TODAY, NoLLM(), patch={"current_city": "karachi", "current_lat": 24.86}
    )
    assert t.preferences.current_city == "karachi" and "Karachi" in t.reply


def test_location_patch_with_vague_text_still_asks_again(catalog):
    t = handle_turn(TripPreferences(), "city", catalog, TODAY, NoLLM(), text="hmm", patch={"current_city": "lahore"})
    assert t.awaiting == "city" and t.preferences.current_city == "lahore"


def test_food_prompt_does_not_turn_a_dislike_into_a_preference(catalog):
    prefs = base(
        food_pref=None,
        start_answered=True,
        stay_answered=True,
        hotel_tier="budget",
        include_stay=True,
        budget_scope="all",
        travel_mode_answered=True,
    )
    turn = handle_turn(prefs, "food_pref", catalog, TODAY, NoLLM(), text="I don't like Chinese food")
    assert turn.awaiting == "food_pref"
    assert turn.preferences.food_pref is None


def test_named_sightseeing_preferences_are_used_by_the_planner(catalog):
    from app.agents.orchestrator import Orchestrator

    prefs = base(
        city="lahore",
        days=1,
        budget=300000,
        group_type="solo",
        group_size=1,
        home_city=None,
        interests_answered=False,
    )
    turn = handle_turn(
        prefs,
        "interests",
        catalog,
        TODAY,
        NoLLM(),
        text="We’d love to see Shalimar Gardens and Lahore Fort, but skip Lahore Zoo.",
    )
    assert len(turn.preferences.preferred_places) == 2
    assert turn.preferences.excluded_places == ["lhr_zoo"]
    assert "Shalimar Gardens" in turn.reply and "Lahore Fort" in turn.reply
    generated = Orchestrator().run(turn.preferences, catalog)
    wanted = set(turn.preferences.preferred_places)
    stops = {
        item["id"] for day in generated["plans"][0]["plan"]["days"] for item in day["items"] if item["kind"] == "stop"
    }
    assert wanted <= stops and "lhr_zoo" not in stops


def test_food_prompt_still_accepts_an_unrelated_trip_edit(catalog):
    prefs = base(food_pref=None)
    turn = handle_turn(prefs, "food_pref", catalog, TODAY, NoLLM(), text="I want to change the budget")
    assert turn.awaiting == "budget"
    assert turn.preferences.food_pref is None
