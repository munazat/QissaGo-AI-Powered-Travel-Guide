"""Questions about a stop (FR-Q1, UC-17): answered only from stored sources, or "not available".

Sources, in order of trust:
  1. QissaGo places data - opening hours, entry fee, visit length, best time, indoors or out.
  2. The place's stored Wikipedia summary (`pois.description`).
  3. For places with a heritage trail, the saved Wikipedia articles the trail is built from.

The answer is the source sentences that best match the question (keyword ranking with a few
question-type cues: "when" wants a year, "who" a name, "how tall" a number). When the local
model is running it may phrase those sentences as a reply, but its wording is kept only if
the grounding check finds nothing in it that the sentences do not say. Nothing found means
"not available" - the app never guesses.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache

from app.heritage.catalog import (
    SourceRef,
    covered_pois,
    load_catalog,
    load_snapshot,
    place_sources,
    select_text,
)
from app.services.llm import LLM

from .grounding import _stem, check, split_sentences, spoken_source

MAX_QUESTION = 300
MAX_SENTENCE_WORDS = 70

# Words that carry no subject of their own in a question.
STOP = set(
    """
    a an the and or but so as at by for from in into of on onto to with is are was were be been being
    has have had do does did can could will would may might shall should i me my we our us you your it its
    this that these those there here what which who whom whose when where why how much many tell about
    please know any some something anything more info information detail details give explain describe
    let lets say said place site visit visiting there's what's it's who's is there are there
    go going see do during happen happened happens get
    """.split()
)
# Question words and the words a source uses for the same thing.
ALIKE = {
    _stem(word): {_stem(a) for a in alts.split()}
    for word, alts in {
        "built": "built build construct constructed commissioned erected founded established completed",
        "build": "built build construct constructed commissioned erected founded established completed",
        "made": "built construct constructed commissioned erected",
        "construction": "built build construct constructed construction commissioned erected completed",
        "restoration": "restored restore restoration renovated renovation repaired",
        "restored": "restored restore restoration renovated renovation repaired",
        "designed": "designed design architect",
        "designer": "designed design architect",
        "architect": "designed design architect",
        "big": "area acre acres hectare hectares square size large largest spread covers",
        "large": "area acre acres hectare hectares square size large largest",
        "size": "area acre acres hectare hectares square size large",
        "tall": "tall high height metre metres feet foot",
        "high": "tall high height metre metres feet foot",
        "height": "tall high height metre metres feet foot",
        "deep": "deep depth metre metres feet",
        "hold": "hold accommodate accommodates capacity",
        "people": "people visitor visitors worshipper worshippers worshiper worshipers person persons",
        "formed": "formed form created landslide",
        "named": "named name called",
    }.items()
}
# Words too common to be the only thing a sentence shares with a question.
WEAK = {_stem(w) for w in "near time day year old new big small good best famous main also make made one".split()}
# Roman Urdu cue words, read as their English meaning.
URDU = {
    "kab": "when",
    "kisne": "who",
    "banaya": "built",
    "banwaya": "built",
    "bani": "built",
    "bana": "built",
    "banai": "built",
    "kyun": "why",
    "kahan": "where",
    "kitna": "how much",
    "kitne": "how much",
    "kitni": "how much",
    "timing": "timings",
    "khulta": "open",
    "khulti": "open",
    "band": "close",
}
YEAR = re.compile(r"\b(1[0-9]{3}|20[0-9]{2})\b")
NUMBER = re.compile(r"\d")
FIGURE = re.compile(r"\d|\b(hundred|thousand|million|dozen)\b", re.I)
RESTORED = re.compile(r"\brestor\w*|\brenovat\w*|\brepair\w*", re.I)


@dataclass
class Passage:
    text: str
    title: str
    url: str
    position: int
    summary: bool = False  # from the place's own stored summary


@dataclass
class Answer:
    status: str  # "answered" | "not_available"
    text: str
    evidence: list[Passage] = field(default_factory=list)
    kind: str = "source"  # "places_data" | "source" | "none"
    generated_by: str = "source-text"
    suggestions: list[str] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)


def _clean(question: str) -> str:
    q = " ".join((question or "").lower().replace("’", "'").split()).strip(" ?!.")
    q = re.sub(r"\bkis ne\b", "kisne", q)
    return " ".join(URDU.get(w, w) for w in q.split())


def _minutes(n: int) -> str:
    hours, mins = divmod(n, 60)
    if not hours:
        return f"{mins} minutes"
    text = f"{hours} hour{'s' if hours > 1 else ''}"
    return text + (f" {mins} minutes" if mins else "")


def _data_answer(q: str, place: dict) -> str | None:
    """Questions the app's own places data answers."""
    name, city = place["name"], place.get("city") or ""
    if re.search(r"\bhow (long|much time)\b|\bduration\b|\btime (needed|required|to spend)\b", q):
        jeep = " It is reached by hired jeep." if place.get("access") == "jeep" else ""
        return f"Plan about {_minutes(place.get('visit_minutes') or 60)} at {name}.{jeep}"
    past = re.search(r"\b(built|build|construct\w*|restor\w*|was|were|did|history|historically)\b", q)
    if not past and re.search(r"\b(open|opens|opening|close|closes|closing|closed|timings?|hours)\b", q):
        start, end = place.get("open_time") or "", place.get("close_time") or ""
        if start == "00:00" and end in ("23:59", "24:00"):
            return f"{name} is open all day."
        return f"{name} is usually open from {start} to {end}. Hours can change on holidays."
    building = re.search(r"\b(built|build|construct\w*|restor\w*)\b", q)
    if not building and re.search(r"\b(fee|fees|ticket|tickets|entry|entrance|price|cost|charges?|how much)\b", q):
        local, foreign = place.get("cost_pp") or 0, place.get("cost_foreign") or 0
        checked = f" (checked {place['checked_on']})" if place.get("checked_on") else ""
        if not local and not foreign:
            return f"Entry to {name} is free{checked}."
        text = f"Entry to {name} is about Rs {local:,} per person for Pakistani visitors"
        if foreign and foreign != local:
            text += f" and Rs {foreign:,} for foreign visitors"
        return text + f"{checked}."
    if re.search(r"\bbest time\b|\bwhen (should|to|can|do) (i |we )?(visit|go|come)\b", q):
        when = {"morning": "in the morning", "evening": "in the late afternoon or evening", "midday": "around midday"}
        return f"The best time to visit {name} is {when.get(place.get('best_time') or '', 'at any time of day')}."
    if re.search(r"\b(indoors?|outdoors?|inside|outside|covered|rain|raining|sun|shade)\b", q):
        if place.get("outdoor"):
            return f"{name} is mostly outdoors, so plan around rain and midday heat."
        return f"{name} is mostly indoors, so it suits a rainy or very hot day."
    if re.search(
        r"^where(?: is|'s)(?: it| this(?: place)?)?$|\b(location|address|directions)\b"
        r"|\bhow (do|can) (i|we) (get|reach|go)\b",
        q,
    ):
        jeep = " The last part is by hired jeep." if place.get("access") == "jeep" else ""
        return f"{name} is in {city}. Use the map button on the plan for directions.{jeep}"
    return None


@lru_cache(maxsize=256)
def _trail_pages(poi_id: str) -> tuple[str, ...]:
    pages: list[str] = []
    if page := place_sources().get(poi_id):
        pages.append(page)
    catalog = load_catalog()
    trail_place = covered_pois(catalog).get(poi_id)
    if trail_place:
        place = catalog.places[trail_place]
        if place.page:
            pages.append(place.page)
        pages += [ref.page for chapter in place.chapters for ref in chapter.sources if ref.page]
    return tuple(dict.fromkeys(pages))


def passages(place: dict) -> list[Passage]:
    """Every source sentence about the place, the stored summary first."""
    out: list[Passage] = []
    title = place.get("wiki_title") or place["name"]
    for sentence in split_sentences(spoken_source(place.get("description") or "")):
        out.append(Passage(sentence, title, place.get("wiki_url") or "", len(out), summary=True))
    for page in _trail_pages(place["id"]):
        snapshot = load_snapshot(page)
        if not snapshot:
            continue
        text = select_text(snapshot, SourceRef(page=page))
        for paragraph in text.split("\n"):
            for sentence in split_sentences(spoken_source(paragraph)):
                if len(sentence.split()) <= MAX_SENTENCE_WORDS:
                    out.append(Passage(sentence, snapshot.get("title") or page, snapshot.get("url") or "", len(out)))
    seen: set[str] = set()
    unique = []
    for p in out:
        key = p.text.lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _terms(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z][a-z'-]+", text.lower()) if w not in STOP and len(w) > 1}


def _rank(q: str, place: dict, found: list[Passage]) -> list[tuple[float, Passage]]:
    name_terms = _terms(f"{place['name']} {place.get('city') or ''}")
    wanted = _terms(q) - name_terms
    strong = wanted - WEAK
    if not strong:
        return []
    # a question word is met by the word itself or one the sources use for it
    alike = {t: ALIKE.get(t, set()) | {t} for t in wanted}
    measure = re.search(r"\bhow (tall|high|big|large|long|wide|many|deep|old|far)\b", q)
    when = re.search(r"\b(when|what year|which year|which century)\b", q)
    building = wanted & {_stem("built"), _stem("build")}
    need = 1 if len(strong) == 1 else 2 if len(strong) <= 3 else math.ceil(len(strong) / 2)
    stems = [_terms(p.text) for p in found]
    counts = {t: sum(1 for terms in stems if alts & terms) for t, alts in alike.items()}
    n = len(found)
    ranked = []
    for passage, terms in zip(found, stems, strict=True):
        met = {t for t, alts in alike.items() if alts & terms}
        if len(met & strong) < need:
            continue
        if measure and not FIGURE.search(YEAR.sub(" ", passage.text)):
            continue  # "how tall" is answered by a figure, not by a mention
        if when and not (YEAR.search(passage.text) or "century" in passage.text.lower()):
            continue
        if building and RESTORED.search(passage.text) and not RESTORED.search(q):
            continue  # a restoration is not the building of the place
        score = sum(math.log(1 + n / counts[t]) for t in met)
        if re.search(r"\b(when|what year|how old|which year|which century|century)\b", q) and YEAR.search(passage.text):
            score += 1.5
        if re.search(r"\bwho\b", q) and re.search(
            r"\b(by|emperor|king|sultan|nawab|ruler|architect)\b", passage.text, re.I
        ):
            score += 1.5
        if re.search(r"\bhow (tall|high|big|large|long|wide|many|deep|old)\b", q) and NUMBER.search(passage.text):
            score += 1.5
        score += 1.0 if passage.summary else 0.0
        score -= passage.position * 0.002  # earlier, more general sentences win a tie
        ranked.append((score, passage))
    ranked.sort(key=lambda x: -x[0])
    return ranked


def suggestions(place: dict, found: list[Passage]) -> list[str]:
    """Questions this place's sources can answer."""
    text = " ".join(p.text for p in found)
    out = []
    if re.search(r"\bbuilt by\b|\bcommissioned by\b|\bconstructed by\b", text):
        out.append("Who built it?")
    if re.search(r"\b(built|constructed|completed|founded|established)\b[^.]*\b(1[0-9]{3}|20[0-9]{2})\b", text):
        out.append("When was it built?")
    return [*out, "What are the timings?", "How much is the entry fee?", "How long should I spend here?"][:4]


ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"answered": {"type": "boolean"}, "answer": {"type": "string"}},
    "required": ["answered", "answer"],
}
SYSTEM_PROMPT = """You answer a traveller's question about {place}, in {city}, for QissaGo.
Use ONLY the EVIDENCE sentences. Answer in one or two short sentences. Do not add any name, date,
number or detail the evidence does not state. If the evidence does not answer the question,
return {{"answered": false, "answer": ""}}. Return ONLY JSON: {{"answered": true, "answer": "..."}}"""


def _phrase(question: str, place: dict, evidence: list[Passage], llm: LLM, timeout: float | None):
    """The model's reply, if it says nothing beyond the evidence; else None."""
    if getattr(llm, "name", "none") == "none":
        return None, []
    source = " ".join(p.text for p in evidence)
    system = SYSTEM_PROMPT.format(place=place["name"], city=place.get("city") or "Pakistan")
    user = "EVIDENCE:\n" + "\n".join(f"- {p.text}" for p in evidence) + f"\n\nQUESTION: {question}"
    try:
        reply = llm.generate_json(system, user, ANSWER_SCHEMA, temperature=0.1, timeout=timeout)
    except Exception:  # model unreachable: the evidence itself is the answer
        return None, []
    if not isinstance(reply, dict) or not reply.get("answered") or not str(reply.get("answer") or "").strip():
        return None, []
    sentences = split_sentences(str(reply["answer"]))
    result = check(sentences, source, [place["name"], place.get("city") or ""])
    if result.dropped or not result.kept or len(sentences) > 3:
        return None, result.dropped
    return " ".join(result.kept), []


def answer_question(question: str, place: dict, llm: LLM, *, timeout: float | None = None) -> Answer:
    """`place` needs id, name, city and the places-data fields; description and wiki fields if any."""
    q = _clean(question)
    found = passages(place)
    if direct := _data_answer(q, place):
        return Answer("answered", direct, kind="places_data", generated_by="places-data")
    if re.fullmatch(r"(what is|what's|tell me about|about|describe|what)( (it|this|this place|here))?", q) or (
        not (_terms(q) - _terms(place["name"])) and found
    ):
        if found:  # "what is this place?": the opening of its summary
            return Answer("answered", " ".join(p.text for p in found[:2]), found[:2])
    ranked = _rank(q, place, found)
    if not ranked:
        name = place["name"]
        return Answer(
            "not_available",
            f"The sources I have for {name} don't say, so I won't guess. "
            "You could ask a guide on site, or try one of these questions.",
            kind="none",
            generated_by="none",
            suggestions=suggestions(place, found),
        )
    best = ranked[0][0]
    evidence = [ranked[0][1]]
    for score, p in ranked[1:3]:
        same = _terms(p.text) & _terms(evidence[0].text)
        smaller = min(len(_terms(p.text)), len(_terms(evidence[0].text))) or 1
        if score >= best * 0.8 and len(same) < 0.35 * smaller and len(evidence) < 2:
            evidence.append(p)
    evidence.sort(key=lambda p: p.position)
    phrased, dropped = _phrase(question, place, evidence, llm, timeout)
    if phrased:
        return Answer("answered", phrased, evidence, generated_by=llm.model or llm.name, dropped=dropped)
    return Answer("answered", " ".join(p.text for p in evidence), evidence, dropped=dropped)
