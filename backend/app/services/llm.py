"""Language model used by the chatbot's preference extractor.

- OllamaLLM: a free open-source model running on your own laptop (https://ollama.com).
- NoLLM: rules only (used when LLM_PROVIDER=none or Ollama is not running).
- FakeLLM: returns fixed answers, used in automated tests.

The chatbot always works without an LLM; the LLM only helps understand messy messages.
"""

from __future__ import annotations

import json
import time
from typing import Protocol

import requests

from app.core.config import get_settings

# JSON shape the model must return (Ollama "structured outputs")
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "city": {"type": ["string", "null"]},
        "start_date": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "days": {"type": ["integer", "null"]},
        "budget_pkr": {"type": ["integer", "null"]},
        "group_type": {"type": ["string", "null"], "enum": ["solo", "couple", "family", "friends", None]},
        "group_size": {"type": ["integer", "null"]},
        "interests": {"type": "array", "items": {"type": "string"}},
        "avoid": {"type": "array", "items": {"type": "string"}},
        "pace": {"type": ["string", "null"], "enum": ["relaxed", "balanced", "packed", None]},
    },
    "required": ["city", "start_date", "days", "budget_pkr", "group_type", "group_size", "interests", "avoid", "pace"],
}

SIGHTSEEING_SCHEMA = {
    "type": "object",
    "properties": {key: {"type": "array", "items": {"type": "string"}} for key in ("interests", "avoid")},
    "required": ["interests", "avoid"],
}

SYSTEM_PROMPT = """You extract trip details from a traveller's message for a Pakistan travel planner.
Return ONLY JSON matching the schema. Use null or [] when the message does not say it. Never guess.
Today is {today}. Known cities: {cities}. Known interests: {interests}.
Rules:
- city: one of the known city ids, else null.
- start_date: YYYY-MM-DD, resolve words like "tomorrow" or "next Friday" from today.
- days: number of trip days. budget_pkr: total budget in Pakistani rupees (50k = 50000, 1 lakh = 100000).
- group_type: solo, couple, family or friends. group_size: number of people if stated.
- interests: known interest ids the user WANTS. avoid: known interest ids the user does NOT want.
- pace: relaxed, balanced or packed.
The bot's last question was about: {awaiting}."""


class LLM(Protocol):
    def extract(self, message: str, context: dict) -> dict | None: ...

    def write(self, prompt: str) -> str | None: ...

    # Narration (app/narration, app/heritage): JSON answers that follow a schema.
    def generate_json(
        self, system: str, user: str, schema: dict, *, temperature: float = 0, timeout: float | None = None
    ) -> dict | None: ...


class NoLLM:
    name = "none"
    model = ""

    def extract(self, message: str, context: dict) -> dict | None:
        return None

    def write(self, prompt: str) -> str | None:
        return None

    def generate_json(self, system: str, user: str, schema: dict, **_) -> dict | None:
        return None


class FakeLLM:
    """For tests: always returns the dict it was created with."""

    name = "fake"
    model = "fake-model"

    def __init__(self, answer: dict | None = None, text: str | None = None, json_answer=None):
        self.answer, self.text = answer, text
        self.calls: list[str] = []
        # Narration tests: a dict, or a function of (system, user) to answer each prompt differently.
        self.json_answer = json_answer
        self.prompts: list[tuple[str, str]] = []

    def extract(self, message: str, context: dict) -> dict | None:
        self.calls.append(message)
        return self.answer

    def write(self, prompt: str) -> str | None:
        self.calls.append(prompt)
        return self.text

    def generate_json(self, system: str, user: str, schema: dict, **_) -> dict | None:
        self.prompts.append((system, user))
        return self.json_answer(system, user) if callable(self.json_answer) else self.json_answer


class OllamaLLM:
    name = "ollama"
    _down_until = 0.0  # if Ollama is not running, don't retry for a minute

    def __init__(self, url: str, model: str, timeout: float):
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout

    def extract(self, message: str, context: dict) -> dict | None:
        if time.time() < OllamaLLM._down_until:
            return None
        prompt = SYSTEM_PROMPT.format(
            today=context.get("today", ""),
            cities=", ".join(context.get("cities", [])),
            interests=", ".join(context.get("interests", [])),
            awaiting=context.get("awaiting") or "nothing",
        )
        schema = EXTRACT_SCHEMA
        options = {"temperature": 0}
        timeout = self.timeout
        if context.get("sightseeing_only"):
            schema = SIGHTSEEING_SCHEMA
            options["num_predict"] = 64
            timeout = max(timeout, 50)
            allowed = ", ".join(context["interests"])
            prompt = (
                f"Classify the traveler's sightseeing preferences. Allowed categories: {allowed}. "
                "Return JSON with interests (categories they want) and avoid (categories they reject). "
                "Infer from plain descriptions. Use empty arrays for unrelated or unclear requests."
            )
        try:
            r = requests.post(
                f"{self.url}/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    "format": schema,
                    "options": options,
                    "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": message}],
                },
                timeout=timeout,
            )
            r.raise_for_status()
            return json.loads(r.json()["message"]["content"])
        except requests.ConnectionError:
            OllamaLLM._down_until = time.time() + 60
            return None
        except Exception:
            return None

    def write(self, prompt: str) -> str | None:
        """Short free text (plan overview). None when Ollama is not available."""
        if time.time() < OllamaLLM._down_until:
            return None
        try:
            r = requests.post(
                f"{self.url}/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    "options": {"temperature": 0.4},
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=self.timeout,
            )
            r.raise_for_status()
            return r.json()["message"]["content"].strip()
        except requests.ConnectionError:
            OllamaLLM._down_until = time.time() + 60
            return None
        except Exception:
            return None

    def generate_json(
        self, system: str, user: str, schema: dict, *, temperature: float = 0, timeout: float | None = None
    ) -> dict | None:
        """Narration: an answer that follows `schema` (Ollama structured outputs), on the same model
        and server as extract() and write(). None when Ollama is not available."""
        if time.time() < OllamaLLM._down_until:
            return None
        try:
            r = requests.post(
                f"{self.url}/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    "format": schema,
                    "options": {"temperature": temperature},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                },
                timeout=timeout or self.timeout,
            )
            r.raise_for_status()
            return json.loads(r.json()["message"]["content"])
        except requests.ConnectionError:
            OllamaLLM._down_until = time.time() + 60
            return None
        except Exception:
            return None


def may_edit_plans(model: LLM) -> bool:
    """The small local model fills in edits nobody asked for, so it never changes a saved plan."""
    return getattr(model, "name", "") != "ollama"


def get_llm() -> LLM:
    s = get_settings()
    if s.llm_provider.lower() == "ollama":
        return OllamaLLM(s.ollama_url, s.ollama_model, s.llm_timeout_seconds)
    return NoLLM()
