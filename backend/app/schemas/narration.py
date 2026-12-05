from __future__ import annotations

from pydantic import BaseModel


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
