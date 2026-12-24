"""Questions about a stop (FR-Q1, UC-17): answered from the sources only, or "not available"."""

from __future__ import annotations

import pytest

from app.api import deps
from app.main import app
from app.narration.questions import answer_question, passages
from app.services.llm import FakeLLM, NoLLM

API = "/api/v1"
FORT = {
    "id": "test_old_fort",
    "name": "Old Fort",
    "city": "Riverton",
    "description": "The Old Fort (local: Purana Qila) is a fortress in Riverton. It was built by Emperor Akbar in "
    "1566. Its walls are 15 metres high. A light show is held in the courtyard every evening. "
    "The gate was restored in 1990 at a cost of 2 million rupees.",
    "wiki_title": "Old Fort",
    "wiki_url": "https://en.wikipedia.org/wiki/Old_Fort",
    "open_time": "08:00",
    "close_time": "18:00",
    "cost_pp": 500,
    "cost_foreign": 1500,
    "visit_minutes": 90,
    "best_time": "morning",
    "outdoor": True,
    "access": "",
    "checked_on": "2026-10-15",
}


def ask(question: str, place: dict = FORT, model=None):
    return answer_question(question, place, model or NoLLM())


@pytest.mark.parametrize(
    "question,expected",
    [
        ("who built it?", "Emperor Akbar"),
        ("kis ne banaya", "Emperor Akbar"),
        ("when was it built", "1566"),
        ("kab bani", "1566"),
        ("how high are the walls", "15 metres"),
        ("is there a light show?", "light show"),
        ("what is this place", "fortress in Riverton"),
    ],
)
def test_answers_come_from_the_source(question, expected):
    found = ask(question)
    assert found.status == "answered" and expected in found.text
    source = " ".join(p.text for p in passages(FORT))
    assert all(p.text in source for p in found.evidence)


@pytest.mark.parametrize(
    "question",
    ["is there parking?", "what did it cost to build", "how deep is the moat", "is there wifi", "dress code"],
)
def test_no_answer_is_said_plainly(question):
    found = ask(question)
    assert found.status == "not_available" and "won't guess" in found.text
    assert "1566" not in found.text and found.suggestions


@pytest.mark.parametrize(
    "question,expected",
    [
        ("what are the timings?", "08:00 to 18:00"),
        ("ticket kitne ka hai", "Rs 500 per person for Pakistani visitors and Rs 1,500 for foreign visitors"),
        ("how long should I spend here", "1 hour 30 minutes"),
        ("is it indoors?", "mostly outdoors"),
        ("best time to visit?", "in the morning"),
        ("where is it", "in Riverton"),
    ],
)
def test_practical_questions_use_places_data(question, expected):
    found = ask(question)
    assert found.kind == "places_data" and expected in found.text


def test_history_questions_are_not_taken_for_practical_ones():
    assert ask("when was the gate restored").kind == "source"
    assert "2 million" in ask("how much did the restoration cost").text


def test_free_places_say_free():
    assert "free" in ask("entry fee?", {**FORT, "cost_pp": 0, "cost_foreign": 0}).text


def test_model_wording_is_kept_only_when_grounded():
    grounded = FakeLLM(json_answer={"answered": True, "answer": "Emperor Akbar built it in 1566."})
    found = ask("who built it", model=grounded)
    assert found.text == "Emperor Akbar built it in 1566." and found.generated_by == "fake-model"
    invented = FakeLLM(json_answer={"answered": True, "answer": "Shah Jahan built it in 1632."})
    found = ask("who built it", model=invented)
    assert found.generated_by == "source-text" and "Emperor Akbar" in found.text and found.dropped
    shrug = FakeLLM(json_answer={"answered": False, "answer": ""})
    assert "Emperor Akbar" in ask("who built it", model=shrug).text


def test_a_question_without_a_source_needs_no_model():
    model = FakeLLM(json_answer={"answered": True, "answer": "There is parking."})
    assert ask("is there parking", model=model).status == "not_available"
    assert model.prompts == []


@pytest.fixture
def no_model():
    app.dependency_overrides[deps.llm] = lambda: NoLLM()
    yield
    app.dependency_overrides.pop(deps.llm, None)


def test_question_api_answers_and_remembers(client, auth, no_model):
    url = f"{API}/stops/lhr_badshahi/questions"
    first = client.post(url, headers=auth, json={"question": "  who   built it? "})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "answered" and "Aurangzeb" in body["answer"]
    assert body["evidence"] and body["licence"] == "CC BY-SA 4.0" and body["question"] == "who built it?"
    missing = client.post(url, headers=auth, json={"question": "is there parking?"}).json()
    assert missing["status"] == "not_available" and missing["suggestions"]
    history = client.get(url, headers=auth).json()
    assert [h["question"] for h in history] == ["who built it?", "is there parking?"]


def test_question_api_rejects_bad_input(client, auth, no_model):
    assert client.post(f"{API}/stops/nowhere/questions", headers=auth, json={"question": "hi there"}).status_code == 404
    url = f"{API}/stops/lhr_badshahi/questions"
    assert client.post(url, headers=auth, json={"question": ""}).status_code == 422
    assert client.post(url, headers=auth, json={"question": "x" * 301}).status_code == 422
    assert client.post(url, headers=auth, json={"question": "  ?  "}).status_code == 422
    assert client.post(url, json={"question": "who built it"}).status_code == 401


def test_a_trail_place_id_finds_its_stop(client, auth, no_model):
    body = client.post(f"{API}/stops/badshahi_mosque/questions", headers=auth, json={"question": "who built it"})
    assert body.status_code == 200 and body.json()["place_id"] == "lhr_badshahi"
    assert client.get(f"{API}/stops/badshahi_mosque/questions", headers=auth).json()[-1]["question"] == "who built it"
