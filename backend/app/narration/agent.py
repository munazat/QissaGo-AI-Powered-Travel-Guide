"""Narration Agent (report Table 5.1 #12): writes a persona-based story for a stop from
stored sources, using the project's local Ollama model through `app.services.llm`.

Flow:
  1. Split the place's stored source text (Wikipedia summary in `pois.description`) into facts.
  2. Ask the model, in the persona's style, for an opening line, one spoken retelling per
     fact, and a closing line.
  3. Ground every sentence (see grounding.py): a retelling must not add anything the source
     does not say, and must keep every number and name of its own fact; the opening and
     closing must not state facts at all.
  4. Any sentence that fails falls back on its own - the original fact sentence, or the
     persona's fixed opening/closing line - so the story keeps its shape and stays true.
  5. If the model is unavailable, the whole narration is the source in the persona's frame,
     the same rules-first idea the chatbot uses.

Every sentence records its origin: "model", "source" or "persona".
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.services.llm import LLM

from .grounding import check, missing_from, split_sentences, spoken_source
from .personas import Persona

MAX_FACTS = 6

NARRATION_SCHEMA = {
    "type": "object",
    "properties": {
        "opening": {"type": "string"},
        "retold": {"type": "array", "items": {"type": "string"}},
        "closing": {"type": "string"},
    },
    "required": ["opening", "retold", "closing"],
}

SYSTEM_PROMPT = """You are {persona_name}, a narrator for QissaGo, a travel app for Pakistan.
You are narrating {place}, in {city}, to a traveller standing there. Style: {style}

You receive numbered FACTS. Return JSON with:
- "opening": one short line that invites the listener in. It must state NO facts.
- "retold": exactly one spoken sentence for each fact, in order, in your style. Keep exactly the
  same facts. Do not add any name, date, number, detail, colour, material, sound, view or opinion
  that the fact does not state.
- "closing": one short reflective line. It must state NO facts.
Sentences under 30 words. Return ONLY the JSON.

Example (an invented place, only to show the format):
FACTS:
1. The Old Bridge is a stone bridge over the river in Riverton.
2. It was completed in 1932.
Answer:
{{"opening": "Come closer, and listen for a moment.",
 "retold": ["Before you is the Old Bridge, a stone bridge across the river in Riverton.",
            "Its builders completed it in 1932."],
 "closing": "Carry this place with you as you walk on."}}"""


@dataclass
class NarrationDraft:
    sentences: list[dict]  # {"text": ..., "origin": "model" | "source" | "persona"}
    generated_by: str  # model name if any model sentence is used, else "source-text" or "none"
    dropped: list[dict] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(s["text"] for s in self.sentences)


# Persona lines used when the model's own opening/closing is unavailable or not fact-free.
FRAMES = {
    "storyteller": ("Come, stand here with me for a moment.", "Take a breath, and let this place stay with you."),
    "historian": ("Let us begin with what the record tells us.", "That is what the record holds about this place."),
    "guide": ("Welcome! Here is a little about where you are standing.", "Enjoy your time here."),
}
DEFAULT_FRAME = ("Here is the story of this place.", "Thank you for listening.")


def _framed(persona: Persona, facts: list[str], dropped: list[dict] | None = None) -> NarrationDraft:
    opening, closing = FRAMES.get(persona.id, DEFAULT_FRAME)
    sentences = (
        [{"text": opening, "origin": "persona"}]
        + [{"text": f, "origin": "source"} for f in facts]
        + [{"text": closing, "origin": "persona"}]
    )
    return NarrationDraft(sentences, "source-text", dropped or [])


def narrate(place: dict, persona: Persona, llm: LLM, *, timeout: float | None = None) -> NarrationDraft:
    """`place` needs: name, city, province, description."""
    source = (place.get("description") or "").strip()
    facts = split_sentences(spoken_source(source))[:MAX_FACTS]  # without language glosses
    if not facts:
        return NarrationDraft(sentences=[], generated_by="none")

    system = SYSTEM_PROMPT.format(
        persona_name=persona.name,
        place=place["name"],
        city=place.get("city") or "Pakistan",
        style=persona.style_prompt,
    )
    numbered = "\n".join(f"{i}. {f}" for i, f in enumerate(facts, 1))
    answer = llm.generate_json(system, f"FACTS:\n{numbered}", NARRATION_SCHEMA, temperature=0.2, timeout=timeout)
    if not isinstance(answer, dict) or not isinstance(answer.get("retold"), list):
        return _framed(persona, facts)

    allowed = [place["name"], place.get("city") or "", place.get("province") or ""]
    opening_fallback, closing_fallback = FRAMES.get(persona.id, DEFAULT_FRAME)
    sentences: list[dict] = []
    dropped: list[dict] = []

    def framing(text: object, fallback: str) -> None:
        # A framing line may add atmosphere words only if it states no fact: checked against
        # an empty source, so any number or name, or more than two content words, fails.
        result = check([str(text or "")], "", allowed)
        if result.kept:
            sentences.append({"text": result.kept[0], "origin": "model"})
        else:
            dropped.extend(result.dropped)
            sentences.append({"text": fallback, "origin": "persona"})

    framing(answer.get("opening"), opening_fallback)
    retold = answer["retold"]
    for i, fact in enumerate(facts):
        candidate = str(retold[i]) if i < len(retold) else ""
        result = check([candidate], source, allowed) if candidate.strip() else None
        lost = missing_from(fact, candidate) if result and result.kept else []
        if result and result.kept and not lost:
            sentences.append({"text": result.kept[0], "origin": "model"})
        else:
            if result:
                dropped.extend(result.dropped)
                if lost:
                    dropped.append({"sentence": candidate, "reason": f"lost facts: {', '.join(lost)}"})
            sentences.append({"text": fact, "origin": "source"})
    framing(answer.get("closing"), closing_fallback)

    used_model = any(s["origin"] == "model" for s in sentences)
    return NarrationDraft(sentences, (llm.model or llm.name) if used_model else "source-text", dropped)
