from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field


class PersonaOut(BaseModel):
    id: str
    name: str
    tone: str
    voice: str
    rate: float
    pitch: float


class NarrationSource(BaseModel):
    title: str
    url: str
    text: str
    licence: str


class DroppedSentence(BaseModel):
    sentence: str
    reason: str


class NarrationSentence(BaseModel):
    text: str
    origin: str  # "model" (retold by the model, grounded) | "source" (stored fact) | "persona" (fixed frame line)


class NarrationResponse(BaseModel):
    place_id: str
    place_name: str
    persona: PersonaOut
    status: str  # "ok" | "no_source"
    sentences: list[NarrationSentence]
    text: str
    generated_by: str  # model name, "source-text" (model unavailable), or "none"
    grounded_in_source: bool
    dropped: list[DroppedSentence]
    cached: bool
    duration_ms: int
    source: NarrationSource
    image: str
    image_credit: str


class QuestionBody(BaseModel):
    question: str = Field(min_length=2, max_length=300)


class QuestionEvidence(BaseModel):
    text: str
    title: str
    url: str


class QuestionAnswer(BaseModel):
    place_id: str
    place_name: str
    question: str
    status: str  # "answered" | "not_available"
    answer: str
    kind: str  # "places_data" (hours, fee, ...) | "source" (stored text) | "none"
    generated_by: str  # model name when it phrased the answer, "source-text", "places-data" or "none"
    evidence: list[QuestionEvidence]
    suggestions: list[str]
    licence: str
    duration_ms: int
    asked_at: dt.datetime | None = None
