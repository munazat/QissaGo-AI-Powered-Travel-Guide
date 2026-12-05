"""Narration (Iteration 3): personas, grounded narration, fallback, caching and the API."""

from __future__ import annotations

import pytest
import requests

from app.api import deps
from app.db.models import Narration, Poi
from app.db.session import SessionLocal
from app.main import app
from app.narration.agent import narrate
from app.narration.grounding import check, missing_from, split_sentences, spoken_source
from app.narration.personas import PERSONAS
from app.services import llm as llm_module
from app.services.llm import FakeLLM, NoLLM, OllamaLLM

API = "/api/v1"
PLACE = {
    "name": "Old Bridge",
    "city": "Riverton",
    "province": "Westland",
    "description": "The Old Bridge (local: Purana Pul) is a stone bridge in Riverton. It was completed in 1932. "
    "It crosses the river near the old market.",
}


def facts(place: dict = PLACE) -> list[str]:
    return split_sentences(spoken_source(place["description"]))


# ----------------------------------------------------------------------------- grounding


def test_spoken_source_drops_glosses():
    assert spoken_source(PLACE["description"]).startswith("The Old Bridge is a stone bridge in Riverton.")


def test_check_drops_invented_numbers_names_and_details():
    source = " ".join(facts())
    result = check(
        [
            "Before you is the Old Bridge in Riverton.",
            "It was completed in 1931.",
            "It was designed by Brunel.",
            "Its white marble arches glow under golden lanterns at dusk.",
        ],
        source,
        ["Old Bridge", "Riverton"],
    )
    assert result.kept == ["Before you is the Old Bridge in Riverton."]
    reasons = [d["reason"] for d in result.dropped]
    assert reasons[0].startswith("number not in source")
    assert reasons[1].startswith("name not in source")
    assert reasons[2].startswith("details not in source")


def test_missing_from_reports_lost_facts():
    fact = "It was completed in 1932."
    assert missing_from(fact, "Builders completed it in 1932.") == []
    assert "1932" in missing_from(fact, "It was completed long ago.")


# ----------------------------------------------------------------------------- agent


def model_answer(retold: list[str], opening="Come closer, and listen.", closing="Carry this place with you.") -> dict:
    return {"opening": opening, "retold": retold, "closing": closing}


def test_agent_uses_model_sentences_that_stay_true():
    llm = FakeLLM(
        json_answer=model_answer(
            [
                "Before you is the Old Bridge, a stone bridge in Riverton.",
                "Its builders completed it in 1932.",
                "It crosses the river, close to the old market.",
            ]
        )
    )
    d = narrate(PLACE, PERSONAS["storyteller"], llm)
    assert d.generated_by == "fake-model"
    assert [s["origin"] for s in d.sentences] == ["model"] * 5
    system, user = llm.prompts[0]
    assert "The Storyteller" in system and "1. The Old Bridge is a stone bridge in Riverton." in user
    assert "Purana Pul" not in user  # glosses are removed before the model sees the source


def test_agent_replaces_each_ungrounded_sentence_with_its_fact():
    llm = FakeLLM(
        json_answer=model_answer(
            [
                "The Old Bridge, built by Brunel, stands in Riverton.",  # invented name
                "It was completed in 1931.",  # wrong number
                "It crosses the river near the old market.",  # fine
            ],
            opening="Built in 1932 by kings, this bridge awaits.",  # states facts: not allowed
        )
    )
    d = narrate(PLACE, PERSONAS["historian"], llm)
    origins = [s["origin"] for s in d.sentences]
    assert origins == ["persona", "source", "source", "model", "model"]
    texts = [s["text"] for s in d.sentences]
    assert texts[1:3] == facts()[:2]
    assert len(d.dropped) == 3


def test_agent_falls_back_to_source_when_model_is_unavailable():
    d = narrate(PLACE, PERSONAS["guide"], NoLLM())
    assert d.generated_by == "source-text"
    assert [s["text"] for s in d.sentences[1:-1]] == facts()
    assert {s["origin"] for s in d.sentences} == {"persona", "source"}


def test_agent_with_no_source_says_so():
    d = narrate({**PLACE, "description": ""}, PERSONAS["guide"], NoLLM())
    assert d.sentences == [] and d.generated_by == "none"


def test_personas_differ_in_style_not_facts():
    assert len(PERSONAS) >= 2  # FR-8.2
    a = narrate(PLACE, PERSONAS["storyteller"], NoLLM())
    b = narrate(PLACE, PERSONAS["historian"], NoLLM())
    assert a.sentences[1:-1] == b.sentences[1:-1]
    assert a.sentences[0] != b.sentences[0]


# ----------------------------------------------------------------------------- shared Ollama call


class _Resp:
    def __init__(self, content: str):
        self.content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"message": {"content": self.content}}


def test_ollama_generate_json_and_extract_share_one_call(monkeypatch):
    sent = []

    def fake_post(url, json, timeout):
        sent.append((url, json, timeout))
        return _Resp('{"sentences": ["ok"]}')

    monkeypatch.setattr(llm_module.requests, "post", fake_post)
    monkeypatch.setattr(OllamaLLM, "_down_until", 0.0)
    llm = OllamaLLM("http://localhost:11434", "qwen2.5:3b", 25)
    assert llm.generate_json("sys", "user", {"type": "object"}, temperature=0.2, timeout=90) == {"sentences": ["ok"]}
    llm.extract("3 days in Lahore", {"today": "2026-01-01", "cities": ["lahore"], "interests": []})
    (u1, body1, t1), (u2, body2, t2) = sent
    assert u1 == u2 == "http://localhost:11434/api/chat"
    assert body1["model"] == body2["model"] == "qwen2.5:3b"
    assert body1["options"]["temperature"] == 0.2 and t1 == 90
    assert body2["options"]["temperature"] == 0 and t2 == 25  # chatbot behaviour unchanged


def test_ollama_down_returns_none(monkeypatch):
    def down(*_, **__):
        raise requests.ConnectionError

    monkeypatch.setattr(llm_module.requests, "post", down)
    monkeypatch.setattr(OllamaLLM, "_down_until", 0.0)
    assert OllamaLLM("http://localhost:1", "m", 1).generate_json("s", "u", {}) is None
    monkeypatch.setattr(OllamaLLM, "_down_until", 0.0)


# ----------------------------------------------------------------------------- API


@pytest.fixture
def model_llm():
    """A fake model that retells Lahore Fort's facts faithfully."""
    with SessionLocal() as db:
        poi = db.get(Poi, "lhr_fort")
        place = {"name": poi.name, "city": "Lahore", "province": "Punjab", "description": poi.description}
    fake = FakeLLM(json_answer=model_answer(facts(place)))
    app.dependency_overrides[deps.llm] = lambda: fake
    yield fake
    app.dependency_overrides[deps.llm] = lambda: NoLLM()
    with SessionLocal() as db:
        db.query(Narration).delete()
        db.commit()


def test_personas_endpoint(client, auth):
    assert client.get(f"{API}/narration/personas").status_code == 401
    personas = client.get(f"{API}/narration/personas", headers=auth).json()
    assert {p["id"] for p in personas} == {"storyteller", "historian", "guide"}
    assert all({"name", "tone", "voice", "rate", "pitch"} <= set(p) for p in personas)


def test_stop_narration_is_written_then_cached(client, auth, model_llm):
    url = f"{API}/stops/lhr_fort/narration?persona=historian"
    first = client.get(url, headers=auth).json()
    assert first["status"] == "ok" and first["generated_by"] == "fake-model"
    assert first["cached"] is False and first["persona"]["id"] == "historian"
    assert first["source"]["url"].startswith("https://en.wikipedia.org/")
    assert first["source"]["licence"] == "CC BY-SA 4.0"
    second = client.get(url, headers=auth).json()
    assert second["cached"] is True and second["sentences"] == first["sentences"]
    assert len(model_llm.prompts) == 1  # served from the cache
    client.get(url + "&refresh=true", headers=auth)
    assert len(model_llm.prompts) == 2


def test_changed_source_makes_cache_stale(client, auth, model_llm):
    url = f"{API}/stops/lhr_fort/narration"
    client.get(url, headers=auth)
    with SessionLocal() as db:
        poi = db.get(Poi, "lhr_fort")
        original = poi.description
        poi.description = original + " It is a fort."
        db.commit()
    try:
        assert client.get(url, headers=auth).json()["cached"] is False
    finally:
        with SessionLocal() as db:
            db.get(Poi, "lhr_fort").description = original
            db.commit()


def test_source_text_fallback_is_not_cached(client, auth):
    url = f"{API}/stops/lhr_fort/narration?persona=guide"
    r = client.get(url, headers=auth).json()
    assert r["generated_by"] == "source-text" and r["cached"] is False
    assert client.get(url, headers=auth).json()["cached"] is False  # tries the model again next time


def test_errors(client, auth):
    assert client.get(f"{API}/stops/lhr_fort/narration").status_code == 401
    assert client.get(f"{API}/stops/nowhere/narration", headers=auth).status_code == 404
    assert client.get(f"{API}/stops/lhr_fort/narration?persona=pirate", headers=auth).status_code == 422


def test_place_without_source(client, auth):
    with SessionLocal() as db:
        poi = db.get(Poi, "lhr_fort")
        original = poi.description
        poi.description = ""
        db.commit()
    try:
        r = client.get(f"{API}/stops/lhr_fort/narration", headers=auth).json()
        assert r["status"] == "no_source" and r["sentences"] == []
    finally:
        with SessionLocal() as db:
            db.get(Poi, "lhr_fort").description = original
            db.commit()
