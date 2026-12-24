"""Everyday requests on the update screen, offline and through a stand-in for the hosted model."""

import datetime as dt

import pytest

from app.api import deps
from app.main import app
from app.services.llm import FakeLLM, GeminiLLM, get_llm
from tests.test_replanning import _apply_preview, _chat_preview, _generated_itinerary


def stops(plan, day=None):
    return [i["id"] for d in plan["days"] if day in (None, d["day"]) for i in d["items"] if i["kind"] == "stop"]


@pytest.fixture
def trip(client, auth):
    made = _generated_itinerary(client, auth, days=3, group_type="friends", group_size=4, home_city="islamabad")
    return made, f"/api/v1/itineraries/{made['id']}"


def chat(client, auth, root, text, **body):
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": text, **body})
    assert response.status_code == 200, response.text
    return response.json()


def apply(client, auth, root, text):
    preview = _chat_preview(client, auth, root, text)
    response = _apply_preview(client, auth, root, text, preview)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    "text,settings",
    [
        ("two more friends are joining us", "Travelers: 6"),
        ("only 2 of us are going now", "Travelers: 2"),
        ("my brother is coming too", "Travelers: 5"),
        ("we will go by bus instead", "Travel by public transport"),
        ("I want a luxury hotel", "Hotel: luxury"),
        ("we are vegetarian", "Food preference: vegetarian"),
    ],
)
def test_facts_change_the_settings_and_keep_the_places(client, auth, trip, text, settings):
    made, root = trip
    preview = _chat_preview(client, auth, root, text)
    assert settings in preview["diff"]["settings"]
    assert stops(preview["plan"]) == stops(made["plan"])


@pytest.mark.parametrize("text", ["postpone the trip by 2 days", "delay everything by 2 days"])
def test_postpone_moves_the_dates_only(client, auth, trip, text):
    made, root = trip
    saved = apply(client, auth, root, text)["plan"]
    first = dt.date.fromisoformat(made["plan"]["days"][0]["date"])
    assert saved["days"][0]["date"] == (first + dt.timedelta(days=2)).isoformat()
    assert stops(saved) == stops(made["plan"])
    assert client.get(root, headers=auth).json()["start_date"] == saved["days"][0]["date"]


def test_pause_asks_how_long_with_buttons(client, auth, trip):
    reply = chat(client, auth, trip[1], "pause the trip")
    assert reply["message"] and [c["label"] for c in reply["choices"]] == ["1 day", "2 days", "3 days", "1 week"]


def test_swap_days(client, auth, trip):
    made, root = trip
    plan = _chat_preview(client, auth, root, "swap day 1 and day 2")["plan"]
    assert set(stops(plan, 1)) == set(stops(made["plan"], 2))
    assert set(stops(plan, 2)) == set(stops(made["plan"], 1))


def test_removed_places_never_come_back(client, auth, trip):
    made, root = trip
    gone = stops(made["plan"])[0]
    name = next(i["name"] for d in made["plan"]["days"] for i in d["items"] if i.get("id") == gone)
    apply(client, auth, root, f"remove {name}")
    for text in ("my budget is now 90k", "change destination to Islamabad", "change destination to Lahore"):
        preview = _chat_preview(client, auth, root, text)
        assert gone not in stops(preview["plan"])
        assert _apply_preview(client, auth, root, text, preview).status_code == 200


def test_lower_budget_trims_instead_of_replacing_the_trip(client, auth, trip):
    made, root = trip
    total = made["plan"]["totals"]["total"]
    preview = _chat_preview(client, auth, root, "make it cheaper")
    assert preview["plan"]["totals"]["total"] <= total * 0.85 + 100
    assert set(stops(preview["plan"])) <= set(stops(made["plan"]))


def test_group_and_mode_change_after_a_visit(client, auth, trip):
    made, root = trip
    seen = stops(made["plan"], 1)[0]
    client.put(root + "/progress", headers=auth, json={"day": 1, "completed_stop_ids": [seen]})
    preview = _chat_preview(client, auth, root, "two more friends are joining us")
    assert stops(preview["plan"]) == stops(made["plan"])
    assert preview["plan"]["totals"]["total"] > made["plan"]["totals"]["total"]


def test_destination_change_after_a_visit_keeps_the_visited_day(client, auth, trip):
    made, root = trip
    seen = stops(made["plan"], 1)[0]
    client.put(root + "/progress", headers=auth, json={"day": 1, "completed_stop_ids": [seen]})
    plan = _chat_preview(client, auth, root, "change destination to Islamabad")["plan"]
    assert stops(plan, 1) == stops(made["plan"], 1)
    assert all(not stop.startswith("lhr_") for stop in stops(plan, 2) + stops(plan, 3))


def test_dislikes_remove_that_kind_everywhere(client, auth, trip):
    made, root = trip
    preview = _chat_preview(client, auth, root, "no more mosques please")
    names = [i["name"].lower() for d in preview["plan"]["days"] for i in d["items"] if i["kind"] == "stop"]
    assert not any("mosque" in name for name in names)


@pytest.mark.parametrize("text", ["hi", "thanks", "what's the plan for day 2?", "what is my total cost?"])
def test_talk_never_changes_the_plan(client, auth, trip, text):
    reply = chat(client, auth, trip[1], text)
    assert reply["message"] and reply["preview"] is None


# ----------------------------------------------------------------- the hosted model path
class Hosted(FakeLLM):
    name = "gemini"


def action(kind, **values):
    return {"type": kind, "place": None, "day": None, "to_day": None, "number": None, "value": None, **values}


def use(answer):
    app.dependency_overrides[deps.llm] = lambda: Hosted(json_answer=answer)


def test_model_actions_are_applied_by_the_planner(client, auth, trip):
    made, root = trip
    use({"intent": "change", "actions": [action("add_people", number=2)], "about": None, "day": None})
    preview = _chat_preview(client, auth, root, "yaar do dost aur aa rahe hain")
    assert "Travelers: 6" in preview["diff"]["settings"]


@pytest.mark.parametrize("intent", ["chat", "question", "unclear"])
def test_model_talk_never_edits(client, auth, trip, intent):
    use({"intent": intent, "actions": [action("remove", day=1)], "about": "cost", "day": None})
    reply = chat(client, auth, trip[1], "tell me a joke")
    assert reply["preview"] is None and reply["message"]


def test_model_cannot_add_a_place_the_app_does_not_know(client, auth, trip):
    use({"intent": "change", "actions": [action("add", place="Eiffel Tower")], "about": None, "day": None})
    reply = chat(client, auth, trip[1], "add the eiffel tower")
    assert reply["preview"] is None and "Eiffel Tower" in reply["message"]


def test_rules_take_over_when_the_model_is_unreachable(client, auth, trip):
    use(None)
    preview = _chat_preview(client, auth, trip[1], "we will go by bus instead")
    assert "Travel by public transport" in preview["diff"]["settings"]


def test_key_selects_gemini_unless_models_are_off(monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_provider", "ollama")
    assert isinstance(get_llm(), GeminiLLM)
    monkeypatch.setattr(settings, "llm_provider", "none")
    assert get_llm().name == "none"


def test_gemini_reads_the_reply_and_survives_errors(monkeypatch):
    sent = {}

    class Reply:
        status_code = 200

        def json(self):
            return {"steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"ok": 1}'}]}]}

    def post(url, **kwargs):
        sent.update(kwargs)
        return Reply()

    monkeypatch.setattr(GeminiLLM, "_down_until", 0.0)
    monkeypatch.setattr("app.services.llm.requests.post", post)
    model = GeminiLLM("test-key", "m", 5)
    schema = {"type": "object", "properties": {"a": {"type": ["string", "null"]}}, "required": ["a"]}
    assert model.generate_json("s", "u", schema) == {"ok": 1}
    assert sent["json"]["response_format"]["schema"] == {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "required": [],
    }
    Reply.status_code = 429
    assert model.generate_json("s", "u", schema) is None
    monkeypatch.setattr(GeminiLLM, "_down_until", 0.0)


# ----------------------------------------------------------------- trip chatbot
def say(catalog, turns):
    from app.agents.intake.conversation import handle_turn
    from app.schemas.preferences import TripPreferences
    from app.services.llm import NoLLM

    prefs, awaiting, turn = TripPreferences(), "city", None
    for text in turns:
        turn = handle_turn(prefs, awaiting, catalog, dt.date(2026, 12, 8), NoLLM(), text, geocode=lambda _: None)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def test_a_new_fact_is_not_taken_as_the_hotel_name(catalog):
    turn = say(
        catalog,
        [
            "3 days in Lahore from Islamabad from tomorrow, 4 friends",
            "include the trip",
            "only lahore",
            "actually we are 5 people now",
        ],
    )
    assert turn.preferences.group_size == 5 and turn.preferences.stay_name is None and turn.awaiting == "stay"


def test_leaving_one_city_for_another_is_one_destination(catalog):
    prefs = say(catalog, ["6 people leaving Islamabad for Lahore"]).preferences
    assert (prefs.city, prefs.home_city, prefs.group_size, prefs.multi) == ("lahore", "islamabad", 6, [])


def test_roman_urdu_numbers(catalog):
    prefs = say(catalog, ["mujhe lahore jana hai 3 din ke liye", "hum 4 log hain", "budget 60 hazar"]).preferences
    assert (prefs.city, prefs.days, prefs.group_size, prefs.budget) == ("lahore", 3, 4, 60000)


def test_a_question_gets_an_answer(catalog):
    assert "Badshahi Mosque" in say(catalog, ["what places can I see in Lahore?"]).reply


# ----------------------------------------------------------------- long drives and nearby places
def test_mountain_drives_take_realistic_time():
    from app.services import distances

    assert 12 <= distances.road_hours("islamabad", "hunza") <= 18
    assert distances.road_hours("lahore", "islamabad") < 5


def test_a_trip_that_is_all_driving_is_explained():
    from app.agents.multi_city import check_time_for_places, drive_notes

    route = [{"from": "Islamabad", "to": "Hunza", "minutes": 786}, {"from": "Hunza", "to": "Islamabad", "minutes": 786}]
    assert "overnight" in drive_notes(route)[0]
    with pytest.raises(ValueError, match="at least 4 days"):
        check_time_for_places([{"plan": {"days": [{"items": []}, {"items": []}], "route": route}}])


def test_a_far_outing_is_ordered_by_location():
    from app.agents.scheduling import order_day

    def place(name, lat, best_time):
        return {"name": name, "lat": lat, "lon": 71.3, "best_time": best_time, "outdoor": False, "score": 1}

    day = [place("fort", 28.70, "morning"), place("mosque", 28.701, "evening"), place("city", 29.40, "any")]
    order = order_day(day, {"hot": False, "rainy": False}, {"lat": 29.39, "lon": 71.3})
    assert [p["name"] for p in order] == ["city", "mosque", "fort"]


@pytest.mark.parametrize(
    "text, amount", [("budget one lakh", 100_000), ("around fifty five thousand", 55_000), ("a lakh", 100_000)]
)
def test_money_in_words(catalog, text, amount):
    assert say(catalog, ["Lahore for 3 days", text]).preferences.budget == amount


def test_running_late_drops_only_what_no_longer_fits(client, auth, trip):
    made, root = trip
    preview = _chat_preview(client, auth, root, "we are running 2 hours late")
    assert len(stops(made["plan"])) - len(stops(preview["plan"])) <= 1


# ----------------------------------------------------------------- the chat's minimum must be plannable
TWO_CITIES = dict(
    city="islamabad",
    days=4,
    group_type="family",
    group_size=3,
    travel_mode="car",
    pace="packed",
    interests=["adventure"],
    multi=[{"city": "islamabad", "days": 2}, {"city": "murree", "days": 2}],
)


@pytest.mark.parametrize("tier", ["budget", "mid", "luxury"])
@pytest.mark.parametrize("extra", [0, 10_000, 45_000, 120_000])
def test_a_budget_the_chat_accepts_always_gives_a_plan(client, auth, catalog, tier, extra):
    from app.agents import costs
    from app.agents.intake.clarifier import floor
    from app.schemas.preferences import TripPreferences

    start = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    asked = {**TWO_CITIES, "start_date": start, "hotel_tier": tier, "budget": 1}
    budget = costs.round_up(floor(TripPreferences(**asked), catalog)) + extra
    response = client.post(
        "/api/v1/itineraries/generate", headers=auth, json={"preferences": {**asked, "budget": budget}}
    )
    assert response.status_code == 200, response.text
    for option in response.json()["itineraries"]:
        totals, notes = option["plan"]["totals"], option["plan"].get("fit_notes", [])
        assert totals["within"] or any("over your budget" in note for note in notes)


@pytest.mark.parametrize(
    "city, days, size, mode", [("kalam", 5, 1, "car"), ("bahawalpur", 3, 1, "taxi"), ("bahawalpur", 1, 3, "taxi")]
)
def test_the_quoted_minimum_works_where_jeeps_or_long_drives_cost_more(client, auth, catalog, city, days, size, mode):
    from app.agents import costs
    from app.agents.intake.clarifier import floor
    from app.schemas.preferences import TripPreferences

    start = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    asked = dict(city=city, days=days, group_size=size, group_type="solo" if size == 1 else "family")
    asked.update(travel_mode=mode, start_date=start, hotel_tier="mid", budget=1)
    asked["budget"] = costs.round_up(floor(TripPreferences(**asked), catalog))
    response = client.post("/api/v1/itineraries/generate", headers=auth, json={"preferences": asked})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "query,place,expected",
    [
        ("something indoor", {"outdoor": False, "tags": ["art"]}, True),
        ("something indoor", {"outdoor": True, "tags": ["art"]}, False),
        ("an outdoor place", {"outdoor": True, "tags": []}, True),
        ("indoor history", {"outdoor": False, "tags": ["history"]}, True),
        ("indoor history", {"outdoor": False, "tags": ["food"]}, False),
        ("something historical", {"outdoor": True, "tags": ["history"]}, True),
        ("a museum", {"category": "Museum", "tags": []}, True),
    ],
)
def test_replacement_kinds_are_read_from_plain_words(query, place, expected):
    from app.replanning.adjust import matches

    assert matches(query)(place) is expected


def test_replace_with_something_indoor_never_picks_an_outdoor_place(client, auth, trip):
    made, root = trip
    first = next(i for i in made["plan"]["days"][0]["items"] if i["kind"] == "stop" and i["outdoor"])
    response = client.post(
        root + "/replan/chat", headers=auth, json={"request_text": f"replace {first['name']} with something indoor"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["preview"], body
    plan = body["preview"]["plan"]
    old = set(stops(made["plan"]))
    new = [i for d in plan["days"] for i in d["items"] if i["kind"] == "stop" and i["id"] not in old]
    assert new and all(not i["outdoor"] for i in new)


def test_replace_with_a_kind_the_city_lacks_keeps_the_plan(client, auth, trip):
    made, root = trip
    first = next(i for i in made["plan"]["days"][0]["items"] if i["kind"] == "stop")
    response = client.post(
        root + "/replan/chat", headers=auth, json={"request_text": f"replace {first['name']} with a beach"}
    )
    assert response.status_code == 400
    assert "beach" in response.json()["detail"] and "unchanged" in response.json()["detail"]


def test_a_budget_too_low_to_fit_says_the_real_floor(client, auth, trip):
    made, root = trip
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "reduce my budget to 5k"})
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "unchanged" in detail and "lowest available estimate" not in detail
    floor = int(detail.split("costs about Rs ")[1].split(".")[0].replace(",", ""))
    assert 5000 < floor <= made["plan"]["totals"]["total"] + 500


def names_on(plan, day):
    return [i["name"] for d in plan["days"] if d["day"] == day for i in d["items"] if i["kind"] == "stop"]


def test_moving_into_a_full_day_offers_ways_to_make_room(client, auth):
    made = _generated_itinerary(client, auth, city="hunza", days=3, group_type="friends", group_size=4)
    root = f"/api/v1/itineraries/{made['id']}"
    full = 0
    for source, target in ((1, 3), (2, 3), (3, 1), (1, 2)):
        for name in names_on(made["plan"], source):
            body = chat(client, auth, root, f"move {name} to day {target}")
            if body.get("preview"):
                continue
            full += 1
            assert f"Day {target} is already full" in body["message"], body
            for choice in body["choices"]:  # every offer can be applied as it stands
                response = client.post(
                    root + "/replan/preview",
                    headers=auth,
                    json={"request_text": choice["label"], "changes": choice["changes"]},
                )
                assert response.status_code == 200, response.text
                plan = response.json()["plan"]
                assert name in names_on(plan, target) or "instead" in choice["label"]
    assert full, "some move should land on a full day"


def test_adding_a_planned_place_offers_to_move_it(client, auth, trip):
    made, root = trip
    name = names_on(made["plan"], 3)[0]
    body = chat(client, auth, root, f"add {name} on day 1")
    assert not body.get("preview")
    assert "already" in body["message"] and "Day 3" in body["message"]
    same = chat(client, auth, root, f"add {name} on day 3")
    assert same["message"] == f"{name} is already in your plan on Day 3."


def test_an_unknown_stop_is_reported_plainly(client, auth, trip):
    made, root = trip
    response = client.post(root + "/replan/chat", headers=auth, json={"request_text": "skip the zoo"})
    text = response.json().get("detail") or response.json().get("message")
    assert "was not found in this itinerary" not in str(text)


def test_rain_on_a_day_offers_indoor_swaps(client, auth, trip):
    made, root = trip
    day = next(d["day"] for d in made["plan"]["days"] if any(i.get("outdoor") for i in d["items"]))
    body = chat(client, auth, root, f"it's raining on day {day}")
    assert body["choices"], body
    swap, keep = body["choices"]
    preview = client.post(
        root + "/replan/preview", headers=auth, json={"request_text": "rain", "changes": swap["changes"]}
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()["plan"]
    before = set(stops(made["plan"]))
    added = [i for i in plan["days"][day - 1]["items"] if i["kind"] == "stop" and i["id"] not in before]
    assert added and not any(i["outdoor"] for i in added)
    assert plan["days"][day - 1]["weather"]["rainy"]
    kept = client.post(
        root + "/replan/preview", headers=auth, json={"request_text": "rain", "changes": keep["changes"]}
    )
    assert stops(kept.json()["plan"]) == stops(made["plan"])


@pytest.mark.parametrize(
    "text", ["day 2 ko relaxed kar do", "day 2 ko halka kar do", "day 2 is too packed", "day 2 feels hectic"]
)
def test_lighter_day_in_everyday_words(text):
    from app.replanning.understand import read_offline

    actions = read_offline(text, None, None)
    assert [(a.type, a.day) for a in actions] == [("lighter_day", 2)]


@pytest.mark.parametrize(
    "text,day,part",
    [
        ("cancel day 2 afternoon", 2, "afternoon"),
        ("clear the morning of day 1", 1, "morning"),
        ("skip day 3's evening", 3, "evening"),
        ("day 2 ki shaam cancel", 2, "shaam"),
    ],
)
def test_part_of_a_day_is_read(text, day, part):
    from app.replanning.understand import read_offline

    actions = read_offline(text, None, None)
    assert [(a.type, a.day, a.value) for a in actions] == [("clear_part", day, part)]


def test_cancelling_an_afternoon_removes_only_its_stops(client, auth, trip):
    made, root = trip
    day = made["plan"]["days"][1]
    afternoon = [i["id"] for i in day["items"] if i["kind"] == "stop" and 12 <= int(i["start"][:2]) < 17]
    body = chat(client, auth, root, "cancel day 2 afternoon")
    if not afternoon:
        assert "Nothing is planned" in body["message"]
        return
    after = stops(body["preview"]["plan"])
    assert not set(afternoon) & set(after)
    assert set(stops(made["plan"])) - set(afternoon) == set(after)


def test_rain_with_no_indoor_place_free_still_offers_a_choice(client, auth, catalog):
    from app.replanning.contracts import ChangeKind, ChangeRequest
    from app.replanning.understand import rain_offer

    class OutdoorOnly:  # a city whose indoor places are all taken
        def __getattr__(self, name):
            return getattr(catalog, name)

        def pois(self, city):
            return [p for p in catalog.pois(city) if p["outdoor"]]

    made = _generated_itinerary(client, auth, days=3)
    plan, prefs = made["plan"], {**made["preferences"], "city_id": "lahore"}
    day = next(d["day"] for d in plan["days"] if any(i.get("outdoor") for i in d["items"]))
    rain = [ChangeRequest(kind=ChangeKind.UPDATE_CONTEXT, day=day, context={"weather": "rainy"})]
    offer = rain_offer(rain, plan, prefs, OutdoorOnly(), None)
    assert "no other indoor place free" in offer.message
    assert [c.label for c in offer.choices][0] == "Keep the places, just note the rain"


def test_a_very_late_start_keeps_whatever_still_fits(client, auth):
    made = _generated_itinerary(client, auth, city="hunza", days=2, group_type="couple", group_size=2)
    root = f"/api/v1/itineraries/{made['id']}"
    before = names_on(made["plan"], 1)
    body = chat(client, auth, root, "we will reach late on day 1, start at 4pm")
    if body.get("preview"):
        after = names_on(body["preview"]["plan"], 1)
        assert after and set(after) < set(before)
        assert all(i["start"] >= "16:00" for i in body["preview"]["plan"]["days"][0]["items"] if i["kind"] == "stop")
    else:  # nothing at all is open that late: said plainly
        assert "leaves no time" in (body.get("message") or "")
