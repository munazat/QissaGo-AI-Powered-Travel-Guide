"""Narration scripts for historical sub-chapters: written for listening, true to the sources.

A script is independent of the narrator voice. It is stored as a reviewable JSON file
(data/heritage/scripts/<place>/<chapter>.json) with a version number, the exact sources it was
written from, and every sentence's origin. Audio is generated later, per script version and voice.

Writing uses the same rules as the stop narration (app/narration):
  - the facts are sentences from the sources, cleaned for speech;
  - the local model (Ollama) retells each fact for listening, one call per fact;
  - every sentence is checked against the sources (grounding.py); a retelling that adds
    anything or loses part of its fact is replaced by the fact itself;
  - the opening and closing are fixed narrator lines that state nothing (see HOOKS).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.narration.grounding import (
    NARRATIVE,
    _numbers,
    _stem,
    _stems,
    check,
    missing_from,
    split_sentences,
    spoken_source,
)
from app.services.llm import LLM

from .catalog import HERITAGE_DIR, Chapter, Place

SCRIPTS_DIR = HERITAGE_DIR / "scripts"
MAX_FACTS = 6
MAX_FACT_WORDS = 45
# Pauses (ms) the audio generator inserts after each part of a script. Kokoro has no SSML,
# so pacing is shaped with silence between sentences instead of markup.
PAUSES = {"hook": 900, "fact": 450, "last_fact": 800, "closing": 0}

FACT_SCHEMA = {"type": "object", "properties": {"spoken": {"type": "string"}}, "required": ["spoken"]}

# One small call per fact: a 3B model stays faithful to one fact far better than to six at once.
FACT_PROMPT = """You rewrite one fact from Wikipedia so a narrator can read it aloud in QissaGo, an audio
guide to historic places in Pakistan. The listener is at "{chapter}", {place}.

Rules:
- One or two short, natural spoken sentences.
- Use the fact's own words wherever you can. You may reorder it, split it and drop brackets.
- Keep every name, number and claim in the fact.
- Add nothing the fact does not say: no name, date, number, colour, material, feeling, praise
  or detail of your own.
{avoid}Return JSON: {{"spoken": "..."}}

Example. Fact: "The Old Bridge, completed in 1932, is a stone bridge over the river in Riverton."
{{"spoken": "The Old Bridge is a stone bridge over the river in Riverton. It was completed in 1932."}}"""

# Hooks and closings are fixed narrator lines, never written by the model. A small model asked for
# an "engaging opening" invents things ("The Mughal builder hummed softly"), and a hook must not
# state anything the sources do not. These lines state nothing; they only frame the story.
# Chosen by sub-chapter position so a place's chapters do not open or end the same way.
HOOKS = [
    "Stop here for a moment, and listen.",
    "Come closer. There is a story here.",
    "Let us begin with {chapter}.",
    "Take a breath. This is {chapter}.",
    "Before you walk on, listen.",
    "Look around you. Now, listen.",
    "Stand still for a moment. The story starts here.",
    "Listen closely. This is {chapter}.",
]
CLOSINGS = [
    "Remember what you have heard here.",
    "Walk on slowly, and carry the story with you.",
    "That is the story of {chapter}.",
    "Let it stay with you as you go.",
    "And so the story moves on.",
    "Take one more look before you go.",
    "Hold on to this place for a moment longer.",
    "Now, walk on. The next story is waiting.",
]


def frame_lines(place: Place, chapter: Chapter) -> tuple[dict, dict]:
    """The fixed opening and closing narrator lines for a sub-chapter."""
    ids = [c.id for c in place.chapters]
    i = (ids.index(chapter.id) if chapter.id in ids else 0) + int(hashlib.sha256(place.id.encode()).hexdigest(), 16)
    names = {"chapter": chapter.title}
    hook = {"text": HOOKS[i % len(HOOKS)].format(**names), "origin": "persona", "role": "hook"}
    closing = {"text": CLOSINGS[(i + 3) % len(CLOSINGS)].format(**names), "origin": "persona", "role": "closing"}
    return hook, closing


# Sights, sounds and sensations the sources never state: a lead-in may not invent them.
ATMOSPHERE = re.compile(
    r"\b(whisper\w*|echo\w*|shadow\w*|light|lights|breeze\w*|wind\w*|scent\w*|smell\w*|glow\w*|sun\w*|"
    r"dust\w*|ghost\w*|secret\w*|alive|magic\w*|grandeur|masterpiece|testament|majest\w*)\b",
    re.IGNORECASE,
)
LEAD_IN_WORDS = 5  # a first sentence this short, with no fact in it, is a lead-in such as "Look closer."


def select_facts(source_text: str, limit: int = MAX_FACTS) -> list[str]:
    """Source sentences fit to be spoken, in source order, without near-duplicates."""
    facts: list[str] = []
    seen: list[tuple[set[str], set[str]]] = []
    narrative = {_stem(w) for w in NARRATIVE}
    for line in source_text.split("\n"):
        for s in split_sentences(spoken_source(line)):
            words = s.split()
            if len(words) < 5 or len(words) > MAX_FACT_WORDS or not s.endswith((".", "!", "?")):
                continue
            content, nums = _stems(s) - narrative, _numbers(s)
            if any(_repeats(content, nums, c, n) for c, n in seen):
                continue
            facts.append(s)
            seen.append((content, nums))
            if len(facts) == limit:
                return facts
    return facts


def _repeats(content: set[str], nums: set[str], prev_content: set[str], prev_nums: set[str]) -> bool:
    """True when a sentence adds almost nothing new to an earlier one ("414 fountains" twice)."""
    new_words = content - prev_content
    if nums:
        return nums <= prev_nums and bool(content & prev_content) and len(new_words) <= 2
    return len(new_words) <= 1


def _opening(sentence: str) -> list[str]:
    """First two words, ignoring case and punctuation: "Look closer." and "Look closer at..." match."""
    return re.findall(r"[a-z']+", sentence.lower())[:2]


def source_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


@dataclass
class Script:
    place_id: str
    chapter_id: str
    title: str
    version: int
    source_hash: str
    written_on: str
    generated_by: str
    sentences: list[dict]  # {"text", "origin": "model"|"source", "role": "hook"|"fact"|"closing", "pause_ms"}
    references: list[dict]
    dropped: list[dict] = field(default_factory=list)
    status: str = "draft"  # "draft" until reviewed, then "approved"
    history: list[dict] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(s["text"] for s in self.sentences)

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {**self.__dict__, "text_hash": self.text_hash}

    @classmethod
    def from_dict(cls, d: dict) -> Script:
        d = {k: v for k, v in d.items() if k != "text_hash"}
        return cls(**d)


def script_path(place_id: str, chapter_id: str) -> Path:
    return SCRIPTS_DIR / place_id / f"{chapter_id}.json"


def load_script(place_id: str, chapter_id: str) -> Script | None:
    path = script_path(place_id, chapter_id)
    return Script.from_dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None


def current_versions() -> dict[str, int]:
    """ "<place>/<chapter>" -> current script version, for every script on disk."""
    out = {}
    for path in SCRIPTS_DIR.glob("*/*.json"):
        out[f"{path.parent.name}/{path.stem}"] = int(json.loads(path.read_text(encoding="utf-8")).get("version", 1))
    return out


def save_script(script: Script) -> Path:
    path = script_path(script.place_id, script.chapter_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(script.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_script(
    place: Place,
    chapter: Chapter,
    source_text: str,
    references: list[dict],
    llm: LLM,
    *,
    previous: Script | None = None,
    timeout: float | None = None,
) -> Script | None:
    """Writes the script for one sub-chapter. None when the sources give nothing to narrate."""
    facts = select_facts(source_text)
    if not facts:
        return None
    allowed = [place.title, chapter.title, place.location]
    names = {"chapter": chapter.title, "place": place.title}
    dropped: list[dict] = []
    hook, closing = frame_lines(place, chapter)

    sentences: list[dict] = [hook]
    lead_ins: list[str] = []
    for fact in facts:
        avoid = (
            "- Do not begin with any of these, they were already used: " + "; ".join(f'"{x}"' for x in lead_ins) + "\n"
            if lead_ins
            else ""
        )
        prompt = FACT_PROMPT.format(**names, avoid=avoid)
        answer = llm.generate_json(prompt, f'Fact: "{fact}"', FACT_SCHEMA, temperature=0.2, timeout=timeout)
        candidate = str(answer.get("spoken", "")).strip() if isinstance(answer, dict) else ""
        parts = split_sentences(candidate)
        # A short opening sentence with no fact in it ("Look closer.") is a lead-in: keep it only
        # the first time it is used, so the story does not repeat itself.
        if len(parts) > 1 and len(parts[0].split()) <= LEAD_IN_WORDS and not check([parts[0]], "", []).dropped:
            if ATMOSPHERE.search(parts[0]) or any(_opening(parts[0]) == _opening(used) for used in lead_ins):
                parts = parts[1:]
            else:
                lead_ins.append(parts[0])
        candidate = " ".join(parts)
        result = check(parts, source_text, allowed) if parts else None
        whole = result is not None and len(result.kept) == len(parts)
        lost = missing_from(fact, candidate) if whole else []
        if whole and not lost:
            sentences += [{"text": p, "origin": "model", "role": "fact"} for p in parts]
        else:
            if result:
                dropped.extend(result.dropped)
                if lost:
                    dropped.append({"sentence": candidate, "reason": f"lost facts: {', '.join(lost)}"})
            sentences.append({"text": fact, "origin": "source", "role": "fact"})
    sentences.append(closing)

    for i, s in enumerate(sentences):
        last_fact = s["role"] == "fact" and (i + 1 == len(sentences) or sentences[i + 1]["role"] != "fact")
        s["pause_ms"] = PAUSES["last_fact"] if last_fact else PAUSES[s["role"]]

    used_model = any(s["origin"] == "model" for s in sentences)
    script = Script(
        place_id=place.id,
        chapter_id=chapter.id,
        title=chapter.title,
        version=1,
        source_hash=source_hash(source_text),
        written_on=dt.date.today().isoformat(),
        generated_by=(llm.model or llm.name) if used_model else "source-text",
        sentences=sentences,
        references=references,
        dropped=dropped,
    )
    if previous is not None:
        if previous.text_hash == script.text_hash:
            return previous  # nothing changed: keep the version (and its audio)
        script.version = previous.version + 1
        script.history = [
            *previous.history,
            {"version": previous.version, "text_hash": previous.text_hash, "written_on": previous.written_on},
        ]
    return script


def reframe(script: Script, place: Place, chapter: Chapter) -> Script:
    """Replaces a script's opening and closing with the fixed narrator lines (new version if changed)."""
    hook, closing = frame_lines(place, chapter)
    facts = [s for s in script.sentences if s["role"] == "fact"]
    hook, closing = {**hook, "pause_ms": PAUSES["hook"]}, {**closing, "pause_ms": PAUSES["closing"]}
    updated = Script.from_dict({**script.to_dict(), "sentences": [hook, *facts, closing]})
    if updated.text_hash == script.text_hash:
        return script
    updated.version = script.version + 1
    updated.history = [*script.history, {"version": script.version, "text_hash": script.text_hash,
                                          "written_on": script.written_on}]  # fmt: skip
    updated.written_on = dt.date.today().isoformat()
    return updated
