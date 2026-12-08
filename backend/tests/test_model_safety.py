"""The small local model must not edit plans or invent trip details."""

import datetime as dt

import pytest

from app.agents.intake.extractor import extract, grounded
from app.replanning.conversation import NOT_SAFE, follow_up
from app.replanning.interpretation import interpret_changes
from app.replanning.parser import UnsupportedReplanWording
from app.schemas.replanning import ReplanChatBody
from app.services.llm import FakeLLM


class SmallLocalModel(FakeLLM):
    name = "ollama"


PLAN = {"days": [{"day": 1, "items": [{"kind": "stop", "id": "x", "name": "X"}]}], "execution": {}}
DELETE = {"changes": [{"kind": "shorten_trip", "days_to_keep": 1}], "question": ""}


def invented(catalog) -> dict:
    return {
        "city": "lahore",
        "days": 3,
        "start_date": "2026-12-20",
        "budget_pkr": 50000,
        "group_type": "couple",
        "group_size": 2,
        "interests": list(catalog.interests),
        "avoid": list(catalog.interests),
        "pace": "balanced",
    }


@pytest.mark.parametrize("message", ["hi", "I want a luxury hotel", "what's the plan for day 2?"])
def test_local_model_never_edits_a_plan(catalog, message):
    model = SmallLocalModel(json_answer=DELETE, text='{"changes":[{"kind":"start_later","day":1,"minutes":60}]}')
    reply = follow_up(ReplanChatBody(request_text=message), PLAN, {"city": "lahore"}, catalog, model)
    assert reply.message == NOT_SAFE
    with pytest.raises(UnsupportedReplanWording):
        interpret_changes(message, PLAN, {"city": "lahore"}, catalog, model)
    assert model.prompts == [] and model.calls == []


def test_question_saves_nothing_the_model_invented(catalog):
    model = SmallLocalModel(answer=invented(catalog))
    found = extract("what places can I see in Lahore?", catalog, dt.date(2026, 12, 8), model)
    assert found == {"city": "lahore"}


def test_only_stated_details_are_kept(catalog):
    model = SmallLocalModel(answer=invented(catalog))
    found = extract("2 day Lahore trip tomorrow solo", catalog, dt.date(2026, 12, 8), model)
    assert (found["days"], found["group_size"], found["start_date"]) == (2, 1, dt.date(2026, 12, 9))
    assert not {"budget", "pace", "interests", "exclusions"} & found.keys()


def test_described_interests_survive_when_asked(catalog):
    kept = grounded({"interests": ["history"]}, "somewhere with old kingdoms", catalog, "interests")
    assert kept == {"interests": ["history"]}
