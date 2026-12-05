"""Keeps narration true to its source (FR-8.3, AC-18: no facts absent from the sources).

The model is told to use only the stored source text; this check enforces it. A
sentence is dropped when it:
  - contains a number the source does not contain;
  - names a person, place or thing (a capitalised word) the source does not mention;
  - adds descriptive detail the source does not support - several content words that
    are neither in the source nor in a small vocabulary of neutral storytelling words
    (this catches invented colours, materials, sounds, smells, views and crowds).
It is a safety net, not a fact-checker: wording is the model's, facts must be the source's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
YEAR_RANGE = re.compile(r"\b(\d{2})(\d{2})\s*[-–]\s*(\d{2})\b")
# Capitalised words that are not the first word of a sentence ("Mughal", "Aurangzeb").
NAME = re.compile(r"(?<=[a-z,;:—–] )([A-Z][A-Za-z]+)")  # same tokens as WORD
WORD = re.compile(r"[A-Za-z][A-Za-z]+")  # hyphenated words count as their parts
MARKUP = re.compile(r"[\[\]<>{}*#]")
MAX_WORDS = 45
MAX_UNSUPPORTED = 2  # content words a sentence may add beyond the source

# Words that frame a story without asserting a fact about the place.
NARRATIVE = set(
    """
    a an the and or but so as at by for from in into of on onto to with within without over under
    this that these those here there it its it's you your yours we our us they their them he she his her
    is are was were be been being has have had do does did can could will would may might shall should
    not no yes very more most much many some any all each every other such than then too also just only
    still now when where while who whom whose which what how why if because though although once again
    i me my let let's come came go went stand stands standing stood step steps walk walking look looking
    see seen imagine listen listening hear here's welcome visit visits visitor visitors traveller travellers
    today story stories tale tales history historic historical past present time times moment moments
    journey explore exploring discover discovering place places site sites remain remains remained
    began begin begins first last long ago years centuries century era age old older
    around inside outside near beyond across along through behind before after during
    great grand quiet still remember remembered memory memories feel feeling sense heart
    one two three
    built build located lie lies sit sits known call called name named home hold holds make made
    """.split()
)

ALWAYS_OK_NAMES = {"I", "You", "Here", "Today", "Pakistan"}


@dataclass
class GroundingResult:
    kept: list[str] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)


NUMBER_WORDS = {
    w: str(i)
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
        "sixteen seventeen eighteen nineteen twenty".split()
    )
} | {"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90"}
# Spoken narration may spell a number out ("eight bathrooms") where the source has "8", and vice versa.
NUMBER_WORD = re.compile(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", re.IGNORECASE)
# American and British spellings of the same word count as the same word.
SPELLING = {
    "meter": "metre",
    "meters": "metres",
    "color": "colour",
    "colors": "colours",
    "center": "centre",
    "centers": "centres",
    "honor": "honour",
    "jewelry": "jewellery",
    "gray": "grey",
}


def _numbers(text: str) -> set[str]:
    nums = {n.replace(",", "") for n in NUMBER.findall(text)}
    return nums | {NUMBER_WORDS[w.lower()] for w in NUMBER_WORD.findall(text) if w.lower() not in ("one", "zero")}


def source_numbers(text: str) -> set[str]:
    nums = _numbers(text)
    for century, start, end in YEAR_RANGE.findall(text):  # "1631-32" also means 1632
        nums |= {century + start, century + end}
    return nums


def _stem(word: str) -> str:
    w = word.lower().replace("’", "'")
    w = re.sub(r"'s$", "", w)
    w = SPELLING.get(w, w)
    for suffix in ("ically", "ingly", "ments", "ment", "ness", "ings", "ing", "ies", "ied", "es", "ed", "ly", "s"):
        if len(w) > len(suffix) + 3 and w.endswith(suffix):
            return w[: -len(suffix)]
    return w


def _stems(text: str) -> set[str]:
    return {_stem(w) for w in WORD.findall(text)}


def spoken_source(text: str) -> str:
    """Source text fit to be read aloud: drops parenthetical asides such as language glosses
    ("Punjabi: ..., romanised: ..., lit. ...") and conversions ("(49 acres)")."""
    text = re.sub(r"\s*\([^()]*\)", "", text or "")
    text = re.sub(r"\s*\([^()]*\)", "", text)  # one level of nesting
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return [p.strip() for p in parts if p.strip()]


def check(sentences: list[str], source: str, allowed_names: list[str]) -> GroundingResult:
    nums = source_numbers(source)
    known = _stems(" ".join([source, *allowed_names]))
    narrative = {_stem(w) for w in NARRATIVE}
    out = GroundingResult()
    for raw in sentences:
        s = re.sub(r"\s+", " ", (raw or "").strip())
        if not s:
            continue
        reason = None
        if MARKUP.search(s):
            reason = "contains markup"
        elif len(s.split()) > MAX_WORDS:
            reason = "too long to speak naturally"
        else:
            missing_nums = sorted(_numbers(s) - nums)
            names = [n for n in NAME.findall(s) if n not in ALWAYS_OK_NAMES and _stem(n) not in known]
            # Number words are checked as numbers above, not as added detail.
            extra = sorted({_stem(w) for w in WORD.findall(s)} - known - narrative - set(NUMBER_WORDS))
            if missing_nums:
                reason = f"number not in source: {', '.join(missing_nums)}"
            elif names:
                reason = f"name not in source: {', '.join(names)}"
            elif len(extra) > MAX_UNSUPPORTED:
                reason = f"details not in source: {', '.join(extra)}"
        if reason:
            out.dropped.append({"sentence": s, "reason": reason})
        else:
            out.kept.append(s)
    return out


def missing_from(fact: str, retelling: str) -> list[str]:
    """Numbers and names stated in `fact` that `retelling` leaves out."""
    lost = sorted(_numbers(fact) - _numbers(retelling))
    kept_stems = _stems(retelling)
    first_words = {m.group(1) for m in re.finditer(r"(?:^|[.!?]\s+)([A-Z][A-Za-z]+)", fact)}
    for name in NAME.findall(fact):
        if name not in first_words and _stem(name) not in kept_stems:
            lost.append(name)
    # The retelling must also carry most of what the fact says, not just its names.
    narrative = {_stem(w) for w in NARRATIVE}
    content = _stems(fact) - narrative
    if content:
        missing = sorted(content - kept_stems)
        if len(missing) > len(content) / 2:
            lost.extend(missing)
    return lost
