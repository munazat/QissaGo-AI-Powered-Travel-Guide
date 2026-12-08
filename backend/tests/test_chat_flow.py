"""Chat order with the device location: the greeting says where the user is, the start city and
more cities are asked right after the destination, and hotel and budget cover come before the budget.
Also: places near the hotel are preferred, and slow lookups or a slow model never hold up the plans."""

import datetime as dt
import time

from app.agents.destination import NEAR_BONUS, near_bonus
from app.agents.intake.conversation import greeting, handle_turn, reset_place
from app.agents.orchestrator import Orchestrator
from app.schemas.preferences import TripPreferences
from app.services import nearby, plan_extras, plan_text
from app.services.llm import FakeLLM, NoLLM

TODAY = dt.date(2026, 10, 13)
ISLAMABAD = (33.69, 73.05)
API = "/api/v1"


def chat(catalog, *texts, prefs=None):
    prefs, awaiting, turn = prefs or TripPreferences(), "city", None
    for t in texts:
        turn = handle_turn(prefs, awaiting, catalog, TODAY, NoLLM(), text=t)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def in_islamabad():
    return TripPreferences(current_city="islamabad", current_lat=ISLAMABAD[0], current_lon=ISLAMABAD[1])


# ------------------------------------------------------------------ greeting
def test_greeting_says_where_you_are(catalog):
    t = greeting("Dania Waseem", catalog, *ISLAMABAD)
    assert t.reply == "Hi Dania. You are in Islamabad. Plan a trip here, or somewhere else?"
    assert t.suggestions[0] == "Islamabad" and t.suggestions[1] == "Murree"  # nearest first
    assert t.preferences.current_city == "islamabad"


def test_greeting_near_a_city(catalog):
    t = greeting("Dania", catalog, 33.2, 73.3)  # between cities, outside Islamabad
    assert "You are near" in t.reply and t.preferences.current_city is None


def test_greeting_without_location(catalog):
    t = greeting("Dania", catalog)
    assert t.reply.endswith("Tell me about your trip, or start with the city.")
    assert t.preferences.current_lat is None


def test_greeting_far_from_every_city(catalog):
    t = greeting("Dania", catalog, 51.5, -0.12)  # London
    assert t.reply.endswith("Tell me about your trip, or start with the city.")


# ------------------------------------------------------------------ order
def test_location_checked_right_after_city(catalog):
    t = chat(catalog, "Hunza", prefs=in_islamabad())
    assert t.awaiting == "start"
    assert t.reply.endswith("Are you travelling from Islamabad to Hunza?")


def test_more_cities_offered_after_start(catalog):
    t = chat(catalog, "Hunza", "Yes", "Include the trip", prefs=in_islamabad())
    assert t.preferences.home_city == "islamabad" and t.awaiting == "more_cities"
    assert t.suggestions[0] == "Only Hunza"
    assert all(s.startswith("Add ") for s in t.suggestions[1:]) and "Add Islamabad" not in t.suggestions


def test_only_one_city(catalog):
    t = chat(catalog, "Hunza", "Yes", "Include the trip", "Only Hunza", prefs=in_islamabad())
    assert t.preferences.more_answered and not t.preferences.multi and t.awaiting == "days"


def test_add_a_city_makes_a_multi_city_trip(catalog):
    t = chat(catalog, "Hunza", "Yes", "Include the trip", "Add Skardu", prefs=in_islamabad())
    assert [c.city for c in t.preferences.multi] == ["hunza", "skardu"]
    assert t.awaiting == "multi_days" and t.reply.endswith("How many days in Hunza?")


def test_add_a_city_keeps_days_already_given(catalog):
    t = chat(catalog, "5 days in Hunza", "Yes", "Include the trip", "Add Skardu", prefs=in_islamabad())
    assert [(c.city, c.days) for c in t.preferences.multi] == [("hunza", 5), ("skardu", None)]
    assert t.reply.endswith("How many days in Skardu?")


def test_vague_more_cities_answer_asks_again(catalog):
    t = chat(catalog, "Hunza", "Yes", "Include the trip", "hmm", prefs=in_islamabad())
    assert t.awaiting == "more_cities"


def test_unknown_city_answer_does_not_mark_preferences_as_answered(catalog):
    t = handle_turn(
        TripPreferences(city="karachi", days=3, more_answered=False),
        "more_cities",
        catalog,
        TODAY,
        NoLLM(),
        text="Add Hyderabad",
    )
    assert t.awaiting == "more_cities"
    assert not t.preferences.more_answered
    assert not t.preferences.interests_answered
    assert "couldn't add that city" in t.reply


def test_hotel_and_cover_before_budget(catalog):
    t = chat(
        catalog, "Hunza", "Yes", "Include the trip", "Only Hunza", "4 days", "tomorrow", "Couple", prefs=in_islamabad()
    )
    assert t.awaiting == "stay"
    t = chat(
        catalog,
        *("Hunza", "Yes", "Include the trip", "Only Hunza", "4 days", "tomorrow", "Couple"),
        *("No hotel needed", "Include food", "Places and food only", "Own car"),
        prefs=in_islamabad(),
    )
    assert t.awaiting == "budget"
    assert t.preferences.budget_scope == "places_food" and "no_stay" in t.preferences.needs


def test_day_trip_skips_hotel_but_asks_cover(catalog):
    t = chat(catalog, "Lahore", "Already there", "Only Lahore", "1 day", "tomorrow", "Solo")
    assert t.awaiting == "include_food"
    t = chat(catalog, "Lahore", "Already there", "Only Lahore", "1 day", "tomorrow", "Solo", "Include food")
    assert t.awaiting == "budget_scope"


def test_new_city_asks_more_cities_again(catalog):
    p = TripPreferences(more_answered=True)
    reset_place(p)
    assert not p.more_answered


def test_start_api_uses_location(client, auth):
    s = client.post(
        f"{API}/chat/sessions", headers=auth, json={"current_lat": ISLAMABAD[0], "current_lon": ISLAMABAD[1]}
    ).json()
    assert "You are in Islamabad" in s["reply"] and s["suggestions"][0] == "Islamabad"
    t = client.post(f"{API}/chat/sessions/{s['session_id']}/messages", headers=auth, json={"text": "Hunza"}).json()
    assert t["awaiting"] == "start" and "Islamabad" in t["reply"]


def test_start_api_without_body(client, auth):
    s = client.post(f"{API}/chat/sessions", headers=auth)
    assert s.status_code == 201 and "Tell me about your trip" in s.json()["reply"]


def test_start_api_rejects_bad_coordinates(client, auth):
    r = client.post(f"{API}/chat/sessions", headers=auth, json={"current_lat": 200, "current_lon": 0})
    assert r.status_code == 422


# ------------------------------------------------------------------ near the hotel
def test_near_bonus():
    poi = {"lat": 31.52, "lon": 74.35}
    assert near_bonus(poi, {}) == 0
    close = near_bonus(poi, {"stay": {"lat": 31.52, "lon": 74.35}})
    far = near_bonus(poi, {"stay": {"lat": 31.9, "lon": 74.9}})
    assert close == NEAR_BONUS and far == 0
    assert near_bonus(poi, {"start_point": {"lat": 31.53, "lon": 74.35}}) > 0


def test_hotel_location_pulls_places_closer(catalog):
    from app.services.geo import haversine_km

    base = dict(
        city="lahore",
        days=2,
        start_date=TODAY + dt.timedelta(days=30),
        group_type="couple",
        group_size=2,
        budget=300_000,
        interests_answered=True,
    )
    c = catalog.cities["lahore"]
    pois = [p for p in catalog.pois("lahore") if haversine_km(c["lat"], c["lon"], p["lat"], p["lon"]) < 15]
    edge = max(pois, key=lambda p: haversine_km(c["lat"], c["lon"], p["lat"], p["lon"]))  # hotel at the city edge

    def avg_km(prefs):
        plan = Orchestrator().run(prefs, catalog)["plans"][0]["plan"]
        stops = [s for d in plan["days"] for s in d["items"] if s["kind"] == "stop"]
        return sum(haversine_km(edge["lat"], edge["lon"], s["lat"], s["lon"]) for s in stops) / len(stops)

    without = avg_km(TripPreferences(**base))
    near = avg_km(TripPreferences(**base, stay_name="Hotel", stay_lat=edge["lat"], stay_lon=edge["lon"]))
    assert near < without


# ------------------------------------------------------------------ speed
def test_slow_lookups_are_cut_off(catalog, monkeypatch):
    def slow(city, lat, lon, extra=None):
        time.sleep(2)
        return [{"name": "late"}]

    monkeypatch.setattr(nearby, "hotels", slow)
    monkeypatch.setattr(nearby, "food", slow)
    look = plan_extras.Lookup()
    start = time.monotonic()
    look.prefetch([(nearby.food, {}, 31.5, 74.3, None)], seconds=0.2)
    assert time.monotonic() - start < 1.5
    assert look.failed and look.get(nearby.food, {}, 31.5, 74.3, None) == []


def test_lookups_run_side_by_side(monkeypatch):
    def food(city, lat, lon, extra=None):
        time.sleep(0.5)
        return [{"name": f"{lat}"}]

    monkeypatch.setattr(nearby, "food", food)
    look = plan_extras.Lookup()
    start = time.monotonic()
    look.prefetch([(nearby.food, {}, 31.0 + i / 10, 74.3, None) for i in range(4)], seconds=5)
    assert time.monotonic() - start < 1.5  # four half-second lookups together
    assert not look.failed and len(look.memo) == 4


def test_partial_results_have_no_note(catalog, monkeypatch):
    def hotels(city, lat, lon, tier=None):
        return [{"name": "Hotel", "tier": tier, "price_per_night": 9000, "estimated": True}]

    def food(city, lat, lon, pref=None):
        time.sleep(2)
        return []

    monkeypatch.setattr(nearby, "hotels", hotels)
    monkeypatch.setattr(nearby, "food", food)
    monkeypatch.setattr(plan_extras, "EXTRAS_SECONDS", 0.3)
    prefs = TripPreferences(
        city="lahore",
        days=3,
        start_date=TODAY + dt.timedelta(days=30),
        group_type="couple",
        group_size=2,
        budget=200_000,
        interests_answered=True,
    )
    r = Orchestrator().run(prefs, catalog)
    look = plan_extras.Lookup()
    look.prefetch(plan_extras._jobs(r["plans"], r["prefs"], True), seconds=0.3)
    plan_extras.add_extras(r["plans"], r["prefs"], look)
    plan = r["plans"][0]["plan"]
    assert plan["hotels"] and "extras_note" not in plan


class SlowLLM(FakeLLM):
    def write(self, prompt):
        time.sleep(2)
        return "A calm walk through old gardens."


def test_slow_model_falls_back_to_template():
    days = [{"items": [{"kind": "stop", "name": "Lahore Fort"}]}]
    plans = [{"plan": {"days": [dict(d) for d in days]}} for _ in range(3)]
    start = time.monotonic()
    plan_text.add_text(plans, "Lahore", SlowLLM(), seconds=0.2)
    assert time.monotonic() - start < 1.5
    assert all(p["plan"]["overview"] == "Lahore: Lahore Fort." for p in plans)


def test_overviews_written_side_by_side():
    class Half(FakeLLM):
        def write(self, prompt):
            time.sleep(0.5)
            return "A calm walk through old gardens."

    plans = [{"plan": {"days": [{"items": [{"kind": "stop", "name": "Lahore Fort"}]}]}} for _ in range(3)]
    start = time.monotonic()
    plan_text.add_text(plans, "Lahore", Half(), seconds=5)
    assert time.monotonic() - start < 1.4
    assert all(p["plan"]["overview"] == "A calm walk through old gardens." for p in plans)
