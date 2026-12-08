"""API tests: auth, chat, generate, save, list (against the test PostgreSQL database)."""

import datetime as dt

API = "/api/v1"
FUTURE = (dt.date.today() + dt.timedelta(days=20)).isoformat()


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_register_login_me(client):
    r = client.post(
        f"{API}/auth/register", json={"name": "Ali Raza", "email": "Ali@Example.com", "password": "Pass@1234"}
    )
    assert r.status_code == 201
    assert (
        client.post(
            f"{API}/auth/register", json={"name": "Ali", "email": "ali@example.com", "password": "Pass@1234"}
        ).status_code
        == 409
    )
    assert client.post(f"{API}/auth/login", json={"email": "ali@example.com", "password": "nope"}).status_code == 401
    token = client.post(f"{API}/auth/login", json={"email": "ali@example.com", "password": "Pass@1234"}).json()["token"]
    me = client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["name"] == "Ali Raza" and me["email"] == "ali@example.com"


def test_requires_login(client):
    assert client.post(f"{API}/chat/sessions").status_code == 401
    assert client.get(f"{API}/itineraries", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_meta(client):
    data = client.get(f"{API}/meta").json()
    assert {c["id"] for c in data["cities"]} == {
        "lahore",
        "islamabad",
        "karachi",
        "multan",
        "peshawar",
        "murree",
        "hunza",
        "skardu",
        "swat",
        "kalam",
        "bahawalpur",
    }
    assert len(data["interests"]) == 8


def test_chat_to_saved_plan(client, auth):
    s = client.post(f"{API}/chat/sessions", headers=auth).json()
    sid = s["session_id"]
    assert s["awaiting"] == "city"
    t = client.post(
        f"{API}/chat/sessions/{sid}/messages",
        headers=auth,
        json={"text": f"3 days in Lahore from {FUTURE}, family of 4, 90k, history"},
    ).json()
    assert t["awaiting"] == "start"
    details = [
        "Already in Lahore",
        "Only Lahore",
        "Recommend for me",
        "Mid-range",
        "Everything",
        "Include food",
        "Taxi",
        "Desi",
    ]
    for text in details:
        t = client.post(f"{API}/chat/sessions/{sid}/messages", headers=auth, json={"text": text}).json()
    assert t["ready"] and t["awaiting"] == "confirm"
    assert t["preferences"]["hotel_tier"] == "mid" and t["preferences"]["travel_mode"] == "taxi"
    t = client.post(f"{API}/chat/sessions/{sid}/messages", headers=auth, json={"text": "Create plans"}).json()
    assert t["action"] == "generate"

    history = client.get(f"{API}/chat/sessions/{sid}", headers=auth).json()
    assert [m["role"] for m in history["messages"]] == ["bot"] + ["user", "bot"] * (len(details) + 2)

    gen = client.post(f"{API}/itineraries/generate", headers=auth, json={"session_id": sid})
    assert gen.status_code == 200, gen.text
    plans = gen.json()["itineraries"]
    assert len(plans) == 3 and len(gen.json()["trace"]) == 8

    first = plans[0]["id"]
    assert client.get(f"{API}/itineraries", headers=auth).json() == []
    assert client.post(f"{API}/itineraries/{first}/save", headers=auth).json()["saved"] is True
    saved = client.get(f"{API}/itineraries", headers=auth).json()
    assert [p["id"] for p in saved] == [first]
    again = client.get(f"{API}/itineraries/batch/{plans[0]['batch_id']}", headers=auth).json()
    assert len(again) == 3
    client.delete(f"{API}/itineraries/{first}/save", headers=auth)
    assert client.get(f"{API}/itineraries", headers=auth).json() == []


def test_recent_shows_best_option_per_batch(client, auth):
    assert client.get(f"{API}/itineraries/recent", headers=auth).json() == []
    prefs = {
        "city": "lahore",
        "start_date": FUTURE,
        "days": 2,
        "budget": 80000,
        "group_size": 2,
        "group_type": "couple",
    }
    batches = []
    for _ in range(2):
        gen = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})
        assert gen.status_code == 200, gen.text
        batches.append(gen.json()["itineraries"])
    recent = client.get(f"{API}/itineraries/recent", headers=auth).json()
    assert len(recent) == 2
    assert {r["batch_id"] for r in recent} == {b[0]["batch_id"] for b in batches}
    for r in recent:
        options = next(b for b in batches if b[0]["batch_id"] == r["batch_id"])
        assert r["match_score"] == max(o["match_score"] for o in options)
    assert client.get(f"{API}/itineraries/recent").status_code == 401


def test_button_patch(client, auth):
    sid = client.post(f"{API}/chat/sessions", headers=auth).json()["session_id"]
    t = client.post(
        f"{API}/chat/sessions/{sid}/messages",
        headers=auth,
        json={"patch": {"city": "karachi", "days": 2, "group_type": "couple"}},
    ).json()
    assert t["preferences"]["city"] == "karachi" and t["awaiting"] == "start"


def test_generate_from_quick_form(client, auth):
    prefs = {
        "city": "islamabad",
        "start_date": FUTURE,
        "days": 2,
        "budget": 60000,
        "group_type": "friends",
        "group_size": 3,
        "interests": ["nature"],
        "pace": "relaxed",
    }
    r = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})
    assert r.status_code == 200
    plan = r.json()["itineraries"][0]
    assert plan["city_name"] == "Islamabad" and plan["days"] == 2


def test_generate_rejects_incomplete(client, auth):
    r = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": {"city": "lahore"}})
    assert r.status_code == 400 and "Missing" in r.json()["detail"]


def test_cannot_see_other_users_plans(client, auth):
    prefs = {"city": "lahore", "start_date": FUTURE, "days": 1, "budget": 30000, "group_type": "solo"}
    plan_id = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs}).json()[
        "itineraries"
    ][0]["id"]
    other = client.post(
        f"{API}/auth/register", json={"name": "Other", "email": "other@example.com", "password": "Secret@123"}
    ).json()
    r = client.get(f"{API}/itineraries/{plan_id}", headers={"Authorization": f"Bearer {other['token']}"})
    assert r.status_code == 404


def test_lahore_luxury_conflict_generates_distinct_affordable_five_day_options(client, auth):
    prefs = {
        "city": "lahore",
        "start_date": FUTURE,
        "days": 5,
        "budget": 255000,
        "group_type": "friends",
        "group_size": 4,
        "hotel_tier": "luxury",
        "travel_mode": "car",
        "home_city": "islamabad",
        "include_travel": False,
        "include_stay": True,
        "include_fuel": True,
        "food_pref": "anything",
    }
    response = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})
    assert response.status_code == 200, response.text
    generated = response.json()["itineraries"]
    assert len(generated) == 3
    destinations = set()
    for itinerary in generated:
        plan = itinerary["plan"]
        totals = plan["totals"]
        assert totals["within"] and itinerary["total_cost"] == totals["total"] <= 255000
        assert totals["hotel"] in {"mid", "budget"} and totals["travel_to_city"] == 0
        assert "Rs 315,000" in plan["fit_notes"][0]
        assert itinerary["preferences"]["hotel_tier"] == "luxury"
        days = [[item["id"] for item in day["items"] if item["kind"] == "stop"] for day in plan["days"]]
        assert len(days) == 5 and all(len(day) >= 2 for day in days)
        destinations.add(frozenset(stop for day in days for stop in day))
    assert len(destinations) == len(generated)


def test_generation_returns_a_budget_explanation_when_no_option_is_affordable(client, auth):
    prefs = {
        "city": "lahore",
        "start_date": FUTURE,
        "days": 5,
        "budget": 1000,
        "group_type": "friends",
        "group_size": 4,
        "hotel_tier": "luxury",
    }
    response = client.post(f"{API}/itineraries/generate", headers=auth, json={"preferences": prefs})
    assert response.status_code == 400, response.text
    assert "lowest available estimate" in response.json()["detail"]
    assert "Rs 1,000" in response.json()["detail"]
    assert client.get(f"{API}/itineraries/recent", headers=auth).json() == []


def test_one_unique_route_in_generation_batches_and_reopened_chat(client, auth, catalog):
    from app.db.models import ChatSession, Itinerary
    from app.db.session import SessionLocal

    sid = client.post(f"{API}/chat/sessions", headers=auth).json()["session_id"]
    keep = "lhr_fort"
    prefs = {
        "city": "lahore",
        "start_date": FUTURE,
        "days": 1,
        "budget": 50000,
        "group_type": "solo",
        "group_size": 1,
        "excluded_places": [p["id"] for p in catalog.pois("lahore") if p["id"] != keep],
    }
    with SessionLocal() as db:
        db.get(ChatSession, sid).preferences = prefs
        db.commit()
    generated = client.post(f"{API}/itineraries/generate", headers=auth, json={"session_id": sid})
    assert generated.status_code == 200, generated.text
    (only,) = generated.json()["itineraries"]
    assert only["label"] == "Best match"
    assert [i["id"] for d in only["plan"]["days"] for i in d["items"] if i["kind"] == "stop"] == [keep]

    with SessionLocal() as db:
        row = db.get(Itinerary, only["id"])
        legacy_plan = {**row.plan, "label": "Your interests", "plans_note": "Two of the plans visit the same places."}
        legacy_plan["totals"] = {**row.plan["totals"], "hotel": "luxury", "total": row.total_cost + 100}
        legacy = Itinerary(
            user_id=row.user_id,
            session_id=sid,
            batch_id=row.batch_id,
            city_id=row.city_id,
            variant="deepdive",
            title="Interest Deep-Dive",
            match_score=row.match_score + 1,
            total_cost=row.total_cost + 100,
            start_date=row.start_date,
            days=row.days,
            preferences=row.preferences,
            plan=legacy_plan,
            saved=True,
        )
        db.add(legacy)
        db.commit()
        legacy_id = legacy.id

    batch = client.get(f"{API}/itineraries/batch/{only['batch_id']}", headers=auth)
    history = client.get(f"{API}/chat/sessions/{sid}", headers=auth)
    assert batch.status_code == history.status_code == 200
    for options in (batch.json(), history.json()["plans"]):
        assert [option["id"] for option in options] == [only["id"]]
        assert options[0]["label"] == "Best match"
        assert "plans_note" not in options[0]["plan"]
    assert client.get(f"{API}/itineraries/{legacy_id}", headers=auth).status_code == 200
