"""Narrator personas (FR-8.2: at least two).

A persona sets the storytelling style the Narration Agent writes in, and voice hints
the app uses for text-to-speech. Facts never change between personas: every persona
narrates from the same stored source text.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Persona:
    id: str
    name: str
    tone: str
    style_prompt: str
    # Hints for the device text-to-speech voice (the app picks the closest voice it has).
    voice: str  # "female" | "male"
    rate: float  # 1.0 = normal speed
    pitch: float  # 1.0 = normal pitch

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("style_prompt")
        return d


PERSONAS: dict[str, Persona] = {
    p.id: p
    for p in [
        Persona(
            id="storyteller",
            name="The Storyteller",
            tone="Warm and vivid",
            style_prompt=(
                "Warm, vivid, cinematic. Speak to the listener as if you are standing at the "
                "place together. Open with a line that draws them in. Short spoken sentences."
            ),
            voice="female",
            rate=0.95,
            pitch=1.05,
        ),
        Persona(
            id="historian",
            name="The Historian",
            tone="Calm and authoritative",
            style_prompt=(
                "Calm, measured and authoritative, like a documentary narrator. Clear and precise, "
                "with a reflective closing line. Short spoken sentences."
            ),
            voice="male",
            rate=0.9,
            pitch=0.9,
        ),
        Persona(
            id="guide",
            name="The Local Guide",
            tone="Friendly and conversational",
            style_prompt=(
                "Friendly and conversational, like a local guide walking with a visitor. "
                "Light and welcoming. Short spoken sentences."
            ),
            voice="female",
            rate=1.0,
            pitch=1.0,
        ),
    ]
}

DEFAULT_PERSONA = "storyteller"


def get_persona(persona_id: str | None) -> Persona | None:
    return PERSONAS.get(persona_id or DEFAULT_PERSONA)
