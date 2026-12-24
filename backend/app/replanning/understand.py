"""Turn a traveller's sentence into actions the planner already knows how to do.

Two readers produce the same `Action` list: a hosted model (Gemini) when a key is set, and the rules
below when it is not or cannot be reached. Neither changes a plan or writes to the traveller: the
actions are checked here against the plan and the catalogue, the planner applies them, and the app
words every reply.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.agents.intake.extractor import SMALL_TALK, Text, parse_dates
from app.schemas.replanning import ReplanChatBody, ReplanChatResponse
from app.services import osm
from app.services.catalog import Catalog
from app.services.geo import haversine_km
from app.services.llm import LLM

from . import adjust
from .contracts import (
    ChangeKind,
    ChangeRequest,
    ReplanChoice,
    ReplanClarification,
    RouteLocation,
    StopLookupError,
    TripSettings,
)
from .parser import _budget_amount
from .service import _find_poi, _find_stop, apply_change, apply_changes, city_for_day
from .trip_language import _CLAUSE, itinerary_changes

TYPES = (
    "add",
    "remove",
    "replace",
    "move",
    "swap_days",
    "clear_day",
    "lighter_day",
    "exclude",
    "like",
    "set_days",
    "add_days",
    "remove_days",
    "set_people",
    "add_people",
    "remove_people",
    "set_budget",
    "change_budget",
    "cheaper",
    "hotel",
    "no_hotel",
    "stay_at",
    "transport",
    "pace",
    "needs",
    "food_pref",
    "food_off",
    "food_on",
    "start_at",
    "start_later",
    "start_earlier",
    "postpone",
    "new_date",
    "pause",
    "resume",
    "visited",
    "skipped",
    "destination",
    "add_city",
    "remove_city",
    "start_city",
    "end_city",
    "location",
    "rain",
    "clear_part",
    "unsure",
)


class Action(BaseModel):
    type: str
    place: str | None = Field(default=None, max_length=80)
    day: int | None = None
    to_day: int | None = None
    number: int | None = None
    value: str | None = Field(default=None, max_length=80)


class Understanding(BaseModel):
    intent: Literal["change", "question", "chat", "unclear"]
    actions: list[Action] = Field(default_factory=list, max_length=10)
    about: str | None = None
    day: int | None = None


class Ask(Exception):
    """Something is missing: put a question to the traveller instead of guessing."""

    def __init__(self, message: str, choices: list[ReplanChoice] | None = None):
        super().__init__(message)
        self.reply = ReplanChatResponse(message=message, choices=choices or [])


SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["change", "question", "chat", "unclear"]},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(TYPES)},
                    "place": {"type": ["string", "null"]},
                    "day": {"type": ["integer", "null"]},
                    "to_day": {"type": ["integer", "null"]},
                    "number": {"type": ["integer", "null"]},
                    "value": {"type": ["string", "null"]},
                },
                "required": ["type", "place", "day", "to_day", "number", "value"],
            },
        },
        "about": {"type": ["string", "null"], "enum": ["cost", "day", "hotel", "dates", "other", None]},
        "day": {"type": ["integer", "null"]},
    },
    "required": ["intent", "actions", "about", "day"],
}

INSTRUCTIONS = """You read one message a traveller typed on the "update plan" screen of a Pakistan trip planner.
The message may be English, Roman Urdu or a mix, with spelling mistakes. Return only JSON.

intent: "change" if they want the plan altered or state a new fact that affects it; "question" if they only
ask something; "chat" for greetings, thanks or anything not about this trip; "unclear" if you cannot tell what
they want changed. Only "change" has actions. Never add an action the message does not ask for.

Actions (use null for unused fields):
add(place or value=kind of place, day) / remove(place, day; day alone removes that whole day) /
replace(place or day, value=what they would rather have) / move(place, day, to_day) / swap_days(day, to_day) /
clear_day(day) / lighter_day(day) / exclude(value=kind they dislike, e.g. museum, mosque, park, mall, history) /
like(value=interest they want more of) / set_days(number) / add_days(number) / remove_days(number) /
set_people(number) / add_people(number) / remove_people(number) / set_budget(number in PKR) /
change_budget(number in PKR, negative to cut) / cheaper / hotel(value=budget|mid|luxury, or null if unsaid) /
no_hotel / stay_at(place) / transport(value=bus|car|taxi) / pace(value=relaxed|balanced|packed) /
needs(value=kids|elderly|indoor|late_start) / food_pref(value=cuisine) / food_off / food_on /
start_at(value=HH:MM, day) / start_later(number=minutes, day; also for running late) / start_earlier(number, day) /
postpone(number=days, negative to bring earlier) / new_date(value=YYYY-MM-DD) / pause(number=days or null) /
resume / visited(place) / skipped(place) / destination(value=city) / add_city(value=city, number=days) /
remove_city(value=city) / start_city(value=city) / end_city(value=city) / location(place=where they are now) /
rain(day).

Use the exact place names from the data when they mean one of those. Money like 50k = 50000, 1 lakh = 100000,
hazar = thousand. "number" is always a whole number. "about" and "day" describe a question."""


def ask_model(body: ReplanChatBody, plan: dict, prefs: dict, catalog: Catalog, model: LLM) -> Understanding | None:
    """None when the model is unavailable or answered nonsense."""
    done = adjust.recorded(plan)
    cities = {city_for_day(prefs, d["day"]) for d in plan["days"]}
    data = {
        "today": f"{adjust.today():%Y-%m-%d %A}",
        "days": [
            {
                "day": d["day"],
                "date": d.get("date"),
                "stops": [
                    s["name"] + (" (done)" if s["id"] in done else "") for s in d["items"] if s["kind"] == "stop"
                ],
            }
            for d in plan["days"]
        ],
        "other_places": sorted(p["name"] for city in cities for p in catalog.pois(city)),
        "cities": sorted(c["name"] for c in catalog.cities.values()),
        "people": prefs.get("size"),
        "budget": prefs.get("budget"),
        "selected_day": body.selected_day,
        "recent_conversation": [[m.role, m.text] for m in body.messages],
        "unsaved_proposal": [c.model_dump(exclude_defaults=True, mode="json") for c in body.draft],
        "message": body.request_text,
    }
    result = model.generate_json(INSTRUCTIONS, json.dumps(data, ensure_ascii=False), SCHEMA)
    if not result:
        return None
    try:
        understood = Understanding.model_validate(result)
    except ValidationError:
        return None
    if any(action.type not in TYPES for action in understood.actions):
        return None
    return understood


# --------------------------------------------------------------------------- rules (work offline)
NUMBERS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "ek": 1,
    "do": 2,
    "teen": 3,
    "chaar": 4,
    "paanch": 5,
}
N = r"(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|ek|teen|chaar|paanch)"
KINDS = (
    r"(museums?|mosques?|parks?|forts?|malls?|markets?|shrines?|temples?|beach(?:es)?|zoos?|gardens?|tombs?|"
    r"bazaars?|lakes?|shopping|history|historical places|nature|food streets?|chairlifts?)"
)
INTERESTS = {"historical places": "history", "bazaar": "market", "bazaars": "market"}
INTEREST_WORDS = ("food", "art", "adventure", "shopping", "nature", "history")
FILLER = r"^(?:yaar|please|pls|plz|hey|ok(?:ay)?|so|and|also|but|actually|hmm|umm)[, ]+"


def _num(word: str) -> int:
    return int(word) if word.isdigit() else NUMBERS[word]


def _kind(word: str) -> str:
    word = INTERESTS.get(word, word)
    if word in ("shopping", "history", "nature"):
        return word
    return "beach" if word == "beaches" else word.removesuffix("s")


PARTS = {
    "morning": "morning",
    "subah": "morning",
    "afternoon": "afternoon",
    "dopahar": "afternoon",
    "dopehar": "afternoon",
    "evening": "evening",
    "shaam": "evening",
    "sham": "evening",
    "night": "evening",
    "raat": "evening",
}
PART_HOURS = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24)}

SYNONYMS = {"masjid": "mosque", "qila": "fort", "qilla": "fort", "ajaib ghar": "museum", "chirya ghar": "zoo"}
VERBS = ("remove", "delete", "postpone", "replace", "cancel", "include", "shorten", "extend")


def _spelling(text: str) -> str:
    """Common Urdu place words and misspelled verbs ("remve") before the rules read them."""
    for word, meaning in SYNONYMS.items():
        text = re.sub(rf"\b{word}\b", meaning, text)
    words = text.split()
    for index, word in enumerate(words):
        if len(word) >= 5 and word not in (*VERBS, "shorter", "removed", "deleted", "includes", "extended", "extends"):
            close = difflib.get_close_matches(word, VERBS, n=1, cutoff=0.84)
            if close and not word.startswith(close[0]):
                words[index] = close[0]
    return " ".join(words)


def _extra_rules(text: str, day: int | None) -> list[Action] | None:
    """Everyday phrasings about length, people, money, places and time."""

    def act(kind: str, **values) -> list[Action]:
        return [Action(type=kind, **values)]

    def has(pattern: str):
        return re.search(pattern, text)

    if has(r"^(i|we)(?:'ve| have)? changed (my|our) mind$"):
        return act("unsure")
    if m := has(r"^(?:please )?cancel day (\d+)$"):
        return act("remove", day=int(m[1]))
    if m := has(r"\b(?:didn'?t|don'?t|did not|do not) like day (\d+)\b"):
        return act("replace", day=int(m[1]))
    if m := has(r"\bmake day (\d+) (?:a bit |more )?(?:relaxed|relaxing|light|lighter|easy|chill)\b"):
        return act("lighter_day", day=int(m[1]))
    relaxed = r"(?:relaxed|relaxing|light|lighter|easy|chill|halka|halki|aram se|aaram se|aram wala|aaram wala)"
    if m := has(
        rf"\bday (\d+) (?:ko |bhi )?(?:thora |thoda |zara |a bit )?{relaxed} (?:kar do|kardo|karo|kar dein|bana do|banao)\b"
    ):
        return act("lighter_day", day=int(m[1]))
    if m := has(
        r"\bday (\d+) (?:is |feels |looks |seems )?(?:too |very |so |bohat |bahut )?(?:packed|hectic|tiring|rushed|busy|full)\b"
    ):
        if not has(r"\b(move|add|put|keep)\b"):
            return act("lighter_day", day=int(m[1]))
    part = r"(morning|afternoon|evening|night|subah|dopahar|dopehar|shaam|sham|raat)"
    clear = r"(?:cancel|clear|skip|free up|free|drop|remove|empty|hata do|khali kar do|cancel kar do)"
    if (m := has(rf"^(?:please )?{clear} (?:the )?day (\d+)(?:'s)? {part}$")) or (
        m := has(rf"^(?:please )?{clear} (?:the )?{part} of day (\d+)$")
    ):
        number, when = (m[1], m[2]) if m[1].isdigit() else (m[2], m[1])
        return act("clear_part", day=int(number), value=when)
    if m := has(rf"^day (\d+)(?: ki| ka| ke)? {part} (?:cancel|khali|free|hata do|cancel kar do|khali kar do)$"):
        return act("clear_part", day=int(m[1]), value=m[2])
    if day and has(r"\b(empty|fill it|fill day|add more (to|on) day)\b"):
        return act("add", place="another place", day=day)

    # length
    if m := has(rf"\bextend\b.*?\bby {N} (days?|weeks?)\b"):
        return act("add_days", number=_num(m[1]) * (7 if m[2].startswith("week") else 1))
    if m := has(rf"\b(?:leave|go home|return|go back|head back) {N} days? (?:early|earlier|sooner)\b"):
        return act("remove_days", number=_num(m[1]))
    if m := has(r"\b(?:go home|return|go back|head back|end it|finish) after day (\d+)\b"):
        return act("set_days", number=int(m[1]))
    if has(r"^(?:please )?make (?:the |our |my )?trip shorter$"):
        return act("set_days")

    # people
    if has(
        r"\bmy (brother|sister|friend|cousin|mom|mum|dad|mother|father|wife|husband|uncle|aunt) is "
        r"(also )?(coming|joining)\b"
    ):
        return act("add_people", number=1)

    # money
    if has(r"\b(can (only )?(spend|afford)|budget is only|maximum budget)\b") and (amount := _budget_amount(text)):
        return act("set_budget", number=amount)
    if has(r"\bupgrade\b"):
        return act("hotel")

    # where to sleep
    if has(r"\bstay(?:ing)? (?:at|with) (?:our |my |a )?(relative'?s?|friend'?s?|family|uncle'?s?|aunt'?s?)\b"):
        return act("no_hotel")
    if m := has(r"\b(?:want to |will |we'?ll |i'?ll )?stay(?:ing)? (?:near|in|around) (?!\d|day\b)(.+)$"):
        if not has(r"\b(days?|nights?|hours?|minutes?|longer)\b"):
            return act("stay_at", place=m[1])
    if has(r"^no (fast food|chinese|desi food|bbq)\b"):
        return act("food_pref")

    # start city and start time
    if m := has(r"\b(?:we are |we're |i am |i'm )?(?:starting|leaving|coming) from (\w+(?: \w+)??)(?: instead)?$"):
        if day is None and not has(r"\b(here|location|where)\b"):
            return act("start_city", value=m[1])
    if m := has(r"\b(?:start|begin)\b(?: day \d+)?(?: the day)? at (\d{1,2})(?::(\d{2}))?\s*(am|pm)?$"):
        hour = int(m[1]) % 12 + (12 if m[3] == "pm" else 0) if m[3] else int(m[1])
        if 4 <= hour <= 23:
            return act("start_at", value=f"{hour:02d}:{m[2] or '00'}", day=day)

    # progress
    if m := has(r"\b(?:finished|visited|done with|completed) the first (two|three|2|3)\b"):
        names = ["first", "second", "third"][: 2 if m[1] in ("two", "2") else 3]
        return [Action(type="visited", place=name, day=day) for name in reversed(names)]

    # children
    if has(r"\bkid[- ]friendly\b|\b(kids?|children) (are )?with (me|us)\b"):
        return act("needs", value="kids")

    # adding places and cities
    kinds = KINDS[1:-1] + "|food|art|adventure"
    if m := has(
        rf"\b(?:add|put in|include|want)\b (?:some |more |a |an )?({kinds})(?: places?| stops?| spots?)?"
        r"(?: (?:on|to|for) day \d+)?$"
    ):
        word = m[1]
        # "include food" means meals in the plan, not another place to visit
        if word == "food" and not has(r"\b(some|more) food\b|\bfood (places?|stops?|spots?)\b"):
            return None
        return act("add", value=word if word in ("food", "art", "adventure") else _kind(word), day=day)
    if m := has(
        r"^(?:can we |could we |i want to |we want to |i'?d love to |we'?d love to |i'?d like to |"
        r"we'?d like to |let'?s )?(?:also )?(?:see|visit|go to|go and see)\s+(?:the |a |an )?(.+?)"
        rf"(?: for (?:shopping|food|lunch|dinner)| for {N} days?)?(?: (?:on )?day \d+| tomorrow| too| also)?$"
    ):
        if not has(r"\b(not|don'?t|home|hotel|remove|skip)\b") and not has(r"^(?:i |we )?(?:already )?visited"):
            return act("add", place=m[1], day=day, number=_num(m[2]) if m[2] else None)
    return None


def _rule(text: str) -> list[Action] | None:
    """One clause -> actions, or None when these rules are not sure."""

    def act(kind: str, **values) -> list[Action]:
        return [Action(type=kind, **values)]

    def has(pattern: str):
        return re.search(pattern, text)

    day = int(m[1]) if (m := has(r"\bday\s*(\d+)\b")) else None

    if extra := _extra_rules(text, day):
        return extra

    if m := has(r"\bswap\b.*?\bdays?\s*(\d+)\b.*?(?:\bdays?\s*|\band\s+|\bwith\s+)(\d+)\b"):
        return act("swap_days", day=int(m[1]), to_day=int(m[2]))

    # hotel
    if has(r"\b(no hotel|don'?t need (a |any )?hotel|staying (with|at) (relatives|family|a friend|friends))\b"):
        return act("no_hotel")
    if has(r"\b(hotel|stay|room|accommodation)\b") and not has(r"\b(spend|stay (for )?\d)"):
        if has(r"\b(luxury|luxurious|premium|five star|5 star|4 star|four star|nicer|better)\b"):
            return act("hotel", value="luxury")
        if has(r"\b(mid[- ]?range|standard|3 star|three star|medium)\b"):
            return act("hotel", value="mid")
        if has(r"\b(cheap|cheaper|budget hotel|economy|less expensive)\b"):
            return act("hotel", value="budget")
        if m := has(r"\b(?:stay(?:ing)? at|hotel is|our hotel is)\s+(?!home)(.+?)(?: hotel)?$"):
            return act("stay_at", place=m[1])
        if has(r"\b(change|switch|different|another|don'?t like|bad)\b.*\b(hotel|accommodation)\b"):
            return act("hotel")

    # transport
    if m := has(
        r"\b(?:by|take|use|taking|using|switch to|prefer)\s+(?:the |a |our |my )?(bus|taxi|cab|car|public transport|"
        r"daewoo|own car)\b"
    ):
        mode = {"cab": "taxi", "public transport": "bus", "daewoo": "bus", "own car": "car"}.get(m[1], m[1])
        return act("transport", value=mode)
    if has(r"\b(we'?ll|we will|i'?ll|going to) drive\b"):
        return act("transport", value="car")

    # dates
    if has(r"\bresume\b|\bcontinue (the|our|my) (trip|plan)\b"):
        return act("resume")
    if has(r"\b(pause|put .* on hold|on hold)\b"):
        m = has(rf"\b{N}\s*(days?|weeks?)\b")
        return act("pause", number=_num(m[1]) * (7 if m[2].startswith("week") else 1) if m else None)
    if has(r"\b(postpone|delay|push|prepone|move|shift)\b") and has(r"\b(days?|weeks?)\b"):
        if (m := has(rf"\b{N}\s*(days?|weeks?)\b")) and not has(r"\b(to|from) day\b"):
            if has(r"\b(trip|everything|plan|whole|it|all)\b") or has(r"^(please )?(postpone|delay|prepone)\b"):
                shift = _num(m[1]) * (7 if m[2].startswith("week") else 1)
                return act("postpone", number=-shift if has(r"\b(prepone|earlier|forward)\b") else shift)
    if has(
        r"\b(postpone|reschedule)\b|\b(move|shift|change)\b.*\b(trip|dates?)\b|\b(start|leave|go)\b.*\btrip\b|^(we )?(will )?(start|leave|go)\b"
    ):
        dates = parse_dates(Text(text), adjust.today())
        if dates.get("start_date") and day is None:
            return act("new_date", value=dates["start_date"].isoformat())
        if has(r"^(please )?(postpone|reschedule)( the| our| my)?( trip| plan)?$"):
            return act("pause")

    # running late / location
    if m := has(
        rf"\b(?:running|we are|we're|i am|i'm)?\s*(?:{N}|half an)\s*(hours?|hrs?|minutes?|mins?)\s+(late|behind)\b"
    ):
        amount = _num(m[1]) if m[1] else 30
        return act("start_later", number=amount * (60 if m[2].startswith("h") and m[1] else 1), day=day)
    if m := has(
        r"\b(?:i am|i'm|im|we are|we're)\s+(?:currently |now |right now |still )?(?:at|near)\s+(?!home\b|\d)(.+?)"
        r"(?:\s+(?:right )?now)?$"
    ):
        place = re.split(r",|\s+(?:right now|now|plan|so|and|please)\b", m[1])[0]
        return act("location", place=place, day=day)

    # people
    if m := has(
        rf"\b(?:{N}\s+(?:more )?|my )(?:friends?|people|persons?|cousins?|colleagues?)\b.*\b(joining|coming|join|added)\b"
    ):
        return act("add_people", number=_num(m[1]) if m[1] else 1)
    if m := has(
        rf"\b{N}\s+(?:friends?|people|persons?|of us)\b.*\b(cancelled|dropped|not coming|can'?t (come|make it)|left|leaving)\b"
    ):
        return act("remove_people", number=_num(m[1]))
    if m := has(rf"\b(?:only|just)\s+{N}\s+(?:of us|people|persons?)\b"):
        return act("set_people", number=_num(m[1]))

    # length
    if m := has(rf"\bmake (?:it|the trip|this) (?:a )?{N}[ -]days?\b"):
        return act("set_days", number=_num(m[1]))
    if m := has(r"\b(?:one|1|an?|another) (?:more |extra )?day\b"):
        if has(r"\b(need|want|stay|more|extra|another|extend)\b") and not has(r"\b(remove|cut|less|fewer|in )\b"):
            return act("add_days", number=1)
    if m := has(rf"\b{N} (?:more|extra) days?\b"):
        if not has(r"\bin \w+"):
            return act("add_days", number=_num(m[1]))

    # money
    if has(
        r"\b(cheaper|too expensive|too costly|save (some )?money|spend less|reduce (the )?cost|lower (the )?cost|mehnga)\b"
    ):
        return act("cheaper")

    # food and needs
    if has(r"\b(we are|we're|i am|i'm) (all )?(vegetarians?|vegan)\b"):
        return act("food_pref", value="vegetarian")
    if has(r"\b(grand ?(ma|pa|mother|father|parents)|elderly|old parents|wheelchair|can'?t walk (much|far))\b"):
        return act("needs", value="elderly")
    if has(
        r"\b(kids?|children|baby|toddler)\b.*\b(coming|joining|with us)\b|\b(bringing|taking) (the |our |my )?(kids?|children|baby)\b"
    ):
        return act("needs", value="kids")
    if (
        has(r"\b(more relaxed|more relaxing pace|relaxed pace|take it easy|less rushed|slow(er)? pace)\b")
        and day is None
    ):
        return act("pace", value="relaxed")
    if has(r"\b(packed pace|more packed|see more places|as much as possible|busier)\b") and day is None:
        return act("pace", value="packed")

    # likes and dislikes
    if m := has(
        rf"\b(?:no more|no|hate|dislike|not interested in|don'?t like|don'?t want(?: any| to (?:see|visit))?|avoid|skip all|remove all)\s+(?:any |more |the )?{KINDS}\b"
    ):
        singular = not m[1].endswith("s") and has(rf"\bthe {m[1]}\b")
        return act("remove", place=m[1]) if singular else act("exclude", value=_kind(m[1]))
    if m := has(rf"\b(?:love|like|enjoy|want|add|show us)\s+(?:to see )?(?:some )?more\s+{KINDS}\b|\bmore\s+{KINDS}\b"):
        return act("like", value=_kind(m[1] or m[2]))
    if m := has(
        r"\b(?:don'?t|do not) (?:want|wanna|like)(?: to)?(?: (?:go to|visit|see))?\s+(?:the )?(.+?)(?: anymore| any more)?$"
    ):
        if not has(r"\b(hotel|food|budget|plan|trip|this|that|it)\b$"):
            return act("remove", place=m[1], day=day)
    if m := has(r"^(.+?)\s+(?:ko )?(?:hata ?do|hata ?dein|nikal ?do|remove (?:kar ?do|karo))$"):
        return act("remove", place=m[1], day=day)

    # replace a stop or a whole day
    if has(
        r"\b(change|different|new|other|replace|refresh|redo)\b.*\b(places|stops|activities)\b.*\bday\b|^(change|refresh|redo|replace) day \d+$"
    ):
        return act("replace", day=day)
    if m := has(r"^(?:please )?(?:replace|swap|change)\s+(?:the )?(.+?)(?:\s+(?:with|for)\s+(.+))?$"):
        if not has(
            r"\b(budget|hotel|destination|city|food|date|start|group|number|people|interest|transport|days?|time|plan|trip|mode|pace|location)\b"
        ):
            return act("replace", place=m[1], value=m[2], day=day)
    return None


def read_offline(text: str, catalog: Catalog, selected_day: int | None) -> list[Action | ChangeRequest] | None:
    """Actions (and parser edits for the other clauses), or None to leave the message to the parser."""
    clean = " ".join(text.lower().replace("’", "'").split()).strip(" .!?")
    clean = re.sub(r"(\d),(?=\d{3}\b)", r"\1", clean)
    while re.match(FILLER, clean):
        clean = re.sub(FILLER, "", clean, count=1)
    spelled = _spelling(clean)
    corrected, clean = spelled != clean, spelled
    if whole := _extra_rules(clean, int(m[1]) if (m := re.search(r"\bday\s*(\d+)\b", clean)) else None):
        return whole
    clean = re.sub(r",?\s+(?:plan|start|route)(?: me)? from (?:here|there)$", "", clean)
    parts = [p for p in re.split(r"[.!]\s+|\s+and also\s+|\s+but\s+", clean) if p]
    parts = [q.strip(" ,.") for p in parts for q in _CLAUSE.split(p) if q.strip(" ,.")]
    out: list[Action | ChangeRequest] = []
    ruled = corrected
    for part in parts:
        if re.search(r"\b(don'?t|do not|never) (change|move|touch|delay|postpone|remove|cancel)\b", part):
            return None
        if actions := _rule(part):
            out += actions
            ruled = True
            continue
        try:
            out += itinerary_changes(part, catalog, selected_day=selected_day)
        except ValueError:
            return None
    return out if ruled else None


# --------------------------------------------------------------------------- actions -> checked edits
def _city_id(value: str | None, catalog: Catalog) -> str | None:
    if not value:
        return None
    names = {}
    for cid, city in catalog.cities.items():
        for name in (cid, city["name"], *city["aliases"]):
            names[name.lower()] = cid
    close = difflib.get_close_matches(value.lower().strip(), list(names), n=1, cutoff=0.82)
    return names[close[0]] if close else None


def _settings(**values) -> ChangeRequest:
    try:
        return ChangeRequest(kind=ChangeKind.TRIP_SETTINGS, trip=TripSettings(**values))
    except ValidationError:
        raise Ask("That number is outside what I can plan (1 to 7 days, 1 to 30 people).") from None


def _choose(question: str, options: list[tuple[str, ChangeRequest]]) -> Ask:
    return Ask(question, [ReplanChoice(label=label, changes=[change]) for label, change in options])


class _Converter:
    def __init__(self, plan: dict, prefs: dict, catalog: Catalog, selected_day: int | None):
        self.plan, self.prefs, self.catalog, self.selected = plan, prefs, catalog, selected_day

    def first_open_day(self) -> int:
        return min(adjust.locked_days(self.plan), len(self.plan["days"]) - 1) + 1

    def day_now(self, given: int | None) -> int:
        """The day meant when none is said: today's, else the one on screen, else the next one."""
        if given:
            return given
        today = adjust.today().isoformat()
        on_date = next((d["day"] for d in self.plan["days"] if d.get("date") == today), None)
        return on_date or self.selected or self.first_open_day()

    def pois(self, day: int) -> list[dict]:
        return self.catalog.pois(city_for_day(self.prefs, day))

    def need(self, value, question: str):
        if value in (None, ""):
            raise Ask(question)
        return value

    def add_where_it_fits(self, place_id: str, day: int | None) -> ChangeRequest:
        days = [day] if day else [d["day"] for d in self.plan["days"][self.first_open_day() - 1 :]]
        if not day and self.selected in days:
            days = [self.selected, *(d for d in days if d != self.selected)]
        error: ValueError | None = None
        for number in days:
            change = ChangeRequest(kind=ChangeKind.ADD, day=number, place_id=place_id)
            try:
                apply_change(self.plan, self.prefs, change, self.catalog)
                return change
            except ValueError as exc:
                error = exc
        if error and "already in the itinerary" in str(error):
            raise error
        raise Ask("There isn't time for that on any upcoming day. Remove a stop or add a day first.")

    def fits(self, changes: list[ChangeRequest]) -> bool:
        try:
            apply_changes(self.plan, self.prefs, changes, self.catalog)
        except ValueError:
            return False
        return True

    def move(self, change: ChangeRequest) -> list[ChangeRequest]:
        """Move a stop; when the day is full, offer what would make room instead of refusing."""
        try:  # the whole check, joins between days included
            apply_changes(self.plan, self.prefs, [change], self.catalog)
            return [change]
        except (ReplanClarification, StopLookupError):
            raise
        except ValueError as exc:
            if "no longer fit" not in str(exc):
                raise
        index, stop = _find_stop(self.plan["days"], change, adjust.recorded(self.plan))
        target = change.target_day
        options: list[ReplanChoice] = []
        others = [s for s in adjust.stops_of(self.plan["days"][target - 1], self.plan) if s["id"] != stop["id"]]
        for weakest in sorted(others, key=lambda s: (s.get("priority", 0), -s.get("minutes", 60)))[:2]:
            pair = [
                ChangeRequest(kind=ChangeKind.REMOVE, place_id=weakest["id"], day=target),
                change.model_copy(update={"place_id": stop["id"], "day": index + 1}),
            ]
            if self.fits(pair):
                options.append(ReplanChoice(label=f"Move it and drop {weakest['name']}", changes=pair))
        for day in self.plan["days"][self.first_open_day() - 1 :]:
            number = day["day"]
            if number in (target, index + 1) or len(options) >= 4:
                continue
            other = change.model_copy(update={"place_id": stop["id"], "day": index + 1, "target_day": number})
            if city_for_day(self.prefs, number) == city_for_day(self.prefs, index + 1) and self.fits([other]):
                options.append(ReplanChoice(label=f"Move it to Day {number} instead", changes=[other]))
        if not options:
            raise Ask(f"Day {target} is already full, so {stop['name']} does not fit there. Your plan is unchanged.")
        raise Ask(f"Day {target} is already full, so {stop['name']} does not fit as it is. What should I do?", options)

    def already_planned(self, poi: dict, day: int | None) -> None:
        """A place that is already in the plan is moved, not added twice."""
        where = next(
            (
                d["day"]
                for d in self.plan["days"]
                for i in d["items"]
                if i["kind"] == "stop" and i.get("id") == poi["id"]
            ),
            None,
        )
        if where is None:
            return
        if not day or day == where:
            raise Ask(f"{poi['name']} is already in your plan on Day {where}.")
        if poi["id"] in adjust.recorded(self.plan):
            raise Ask(f"You have already been to {poi['name']} on Day {where}.")
        move = ChangeRequest(kind=ChangeKind.MOVE, place_id=poi["id"], day=where, target_day=day)
        try:
            self.move(move)
        except Ask as ask:
            if not ask.reply.choices:
                raise
            raise Ask(
                f"{poi['name']} is already on Day {where}, and Day {day} is too full to take it. What should I do?",
                ask.reply.choices,
            ) from None
        except ValueError as exc:
            raise Ask(str(exc)) from None
        raise Ask(
            f"{poi['name']} is already on Day {where}. Should I move it to Day {day}?",
            [ReplanChoice(label=f"Move it to Day {day}", changes=[move])],
        )

    def clear_part(self, number: int, when: str) -> list[ChangeRequest]:
        """Free the morning, afternoon or evening of a day: its upcoming stops that start then."""
        if not 1 <= number <= len(self.plan["days"]):
            raise Ask(f"This trip has {len(self.plan['days'])} day(s). Which day did you mean?")
        name = PARTS[when]
        low, high = PART_HOURS[name]
        day = self.plan["days"][number - 1]
        gone = [s for s in adjust.stops_of(day, self.plan) if s.get("start") and low <= int(s["start"][:2]) < high]
        if not gone:
            raise Ask(f"Nothing is planned for the {name} of Day {number}, so there is nothing to cancel.")
        return [ChangeRequest(kind=ChangeKind.REMOVE, place_id=s["id"], day=number) for s in gone]

    def add(self, a: Action) -> list[ChangeRequest]:
        if (a.value or "").lower() in INTEREST_WORDS and not a.place:
            return self.like(Action(type="like", value=a.value.lower()))[:1]
        if city := _city_id(a.place or a.value, self.catalog):
            return [_settings(append_city=city, city_days=a.number or 1)]
        wanted = self.need(a.place or a.value, "Which place should I add?")
        day = a.day or self.first_open_day()
        if wanted.lower() in ("any", "something", "a place", "another place", "one more place"):
            wanted = "another place"
            return [ChangeRequest(kind=ChangeKind.ADD, day=a.day or self.selected or day, place_id=wanted)]
        try:
            poi = _find_poi(self.pois(day), wanted, [])
        except ValueError as exc:
            raise Ask(str(exc)) from None
        if poi is None:
            if a.value or re.fullmatch(KINDS, wanted.lower()):
                return self.like(Action(type="like", value=_kind(wanted.lower())))
            raise Ask(f"I don't have {wanted} in {self.catalog.cities[city_for_day(self.prefs, day)]['name']}.")
        self.already_planned(poi, a.day)
        return [self.add_where_it_fits(poi["id"], a.day)]

    def like(self, a: Action) -> list[ChangeRequest]:
        kind = self.need(a.value, "What would you like to see more of?")
        test = adjust.matches(kind)
        used = {i.get("id") for d in self.plan["days"] for i in d["items"] if i["kind"] == "stop"}
        changes: list[ChangeRequest] = []
        for day in self.plan["days"][self.first_open_day() - 1 :]:
            taken = used | {c.place_id for c in changes}
            pool = [p for p in self.pois(day["day"]) if p["id"] not in taken and test(p)]
            for poi in sorted(pool, key=lambda p: -p.get("priority", 0)):
                change = ChangeRequest(kind=ChangeKind.ADD, day=day["day"], place_id=poi["id"])
                try:
                    apply_change(self.plan, self.prefs, change, self.catalog)
                except ValueError:
                    continue
                changes.append(change)
                break
        if not changes:
            raise Ask(f"There is no more room or no other {kind} place. Try replacing a stop instead.")
        return changes[:3]

    def point(self, name: str, day: int) -> tuple[str, float, float]:
        """A named spot in the day's city: from the catalogue, else a map search."""
        city = self.catalog.cities[city_for_day(self.prefs, day)]
        try:
            hit = _find_poi(self.pois(day), name, [])
        except ValueError:
            hit = None
        if hit is None:
            try:
                hit = osm.geocode(f"{name}, {city['name']}")
            except Exception:  # map search offline
                hit = None
        if not hit or haversine_km(hit["lat"], hit["lon"], city["lat"], city["lon"]) > 100:
            raise Ask(f"I couldn't find '{name}' around {city['name']}. Try a landmark, or share your location.")
        return (hit.get("name") or name.title())[:80], hit["lat"], hit["lon"]

    def convert(self, a: Action) -> list[ChangeRequest]:
        kind, days = a.type, len(self.plan["days"])
        K = ChangeKind
        if kind == "add":
            return self.add(a)
        if kind == "like":
            return self.like(a)
        if kind == "remove":
            if city := _city_id(a.place, self.catalog):
                return [_settings(remove_city=city)]
            if a.place:
                return [ChangeRequest(kind=K.REMOVE, place_id=a.place, day=a.day)]
            return [ChangeRequest(kind=K.SHORTEN_TRIP, day=self.need(a.day, "Which stop or day should I remove?"))]
        if kind == "replace":
            if not (a.place or a.day):
                raise Ask("Which stop or day would you like to change?")
            return [ChangeRequest(kind=K.REPLACE, place_id=a.place, day=a.day, query=a.value and _kind(a.value))]
        if kind == "move":
            place = self.need(a.place, "Which stop should I move?")
            target = self.need(a.to_day, f"Which day should {place} move to?")
            if not 1 <= target <= days:
                raise Ask(f"This trip has {days} day(s). Which day should {place} move to?")
            return self.move(ChangeRequest(kind=K.MOVE, place_id=place, day=a.day, target_day=target))
        if kind == "swap_days":
            if not (a.day and a.to_day):
                raise Ask("Which two days should I swap?")
            return [ChangeRequest(kind=K.SWAP_DAYS, day=a.day, target_day=a.to_day)]
        if kind == "clear_day":
            return [ChangeRequest(kind=K.CLEAR_STOPS, day=self.day_now(a.day))]
        if kind == "lighter_day":
            from .conversation import lighten_day

            body = ReplanChatBody(request_text="lighter", selected_day=self.day_now(a.day))
            result = lighten_day(body, self.plan, recognized_goal=True)
            if isinstance(result, ReplanChatResponse):
                raise Ask(result.message or "Which day would you like to make lighter?")
            return result
        if kind == "exclude":
            return [ChangeRequest(kind=K.EXCLUDE, query=_kind(self.need(a.value, "What should I leave out?").lower()))]
        if kind == "set_days":
            return [_settings(days=self.need(a.number, "How many days should the trip be?"))]
        if kind in ("add_days", "remove_days"):
            n = a.number or 1
            return [_settings(days_delta=n if kind == "add_days" else -n)]
        if kind == "set_people":
            return [_settings(group_size=self.need(a.number, "How many people are travelling now?"))]
        if kind in ("add_people", "remove_people"):
            n = a.number or 1
            return [_settings(group_delta=n if kind == "add_people" else -n)]
        if kind == "set_budget":
            return [_settings(budget=self.need(a.number, "What is the new total budget in rupees?"))]
        if kind == "change_budget":
            return [_settings(budget_delta=self.need(a.number, "By how many rupees?"))]
        if kind == "cheaper":
            total = self.plan.get("totals", {}).get("total")
            if not total:
                raise Ask("What total budget should I aim for?")
            return [_settings(budget=int(round(total * 0.85, -2)))]
        if kind == "hotel":
            if a.value in ("budget", "mid", "luxury"):
                return [_settings(hotel_tier=a.value)]
            raise _choose(
                "Which kind of hotel would you like?",
                [
                    (label, _settings(hotel_tier=tier))
                    for label, tier in (("Budget", "budget"), ("Mid-range", "mid"), ("Luxury", "luxury"))
                ],
            )
        if kind == "no_hotel":
            return [_settings(no_stay=True)]
        if kind == "transport":
            if a.value in ("bus", "car", "taxi"):
                return [_settings(travel_mode=a.value)]
            raise _choose(
                "How will you travel?",
                [
                    (label, _settings(travel_mode=m))
                    for label, m in (("Bus", "bus"), ("Own car", "car"), ("Taxi", "taxi"))
                ],
            )
        if kind == "pace":
            if a.value not in ("relaxed", "balanced", "packed"):
                raise Ask("Would you like a relaxed, balanced or packed pace?")
            return [_settings(pace=a.value)]
        if kind == "needs":
            if a.value not in ("kids", "elderly", "indoor", "late_start"):
                raise Ask("What should I plan for?")
            return [_settings(needs=[a.value])]
        if kind == "food_pref":
            return [_settings(food_pref=self.need(a.value, "What food would you like?")[:30])]
        if kind in ("food_off", "food_on"):
            return [_settings(include_food=kind == "food_on")]
        if kind == "start_at":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", a.value or ""):
                raise Ask("What time should the day start? For example 10:00.")
            return [ChangeRequest(kind=K.START_LATER, day=self.day_now(a.day), start_time=a.value)]
        if kind in ("start_later", "start_earlier"):
            minutes = max(15, min(240, a.number or 60))
            return [
                ChangeRequest(
                    kind=K.START_LATER, day=self.day_now(a.day), minutes=minutes, earlier=kind == "start_earlier"
                )
            ]
        if kind in ("postpone", "pause"):
            if a.number:
                return [ChangeRequest(kind=K.POSTPONE, shift_days=a.number)]
            raise _choose(
                "For how many days should I push the remaining plan back?",
                [
                    (label, ChangeRequest(kind=K.POSTPONE, shift_days=n))
                    for label, n in (("1 day", 1), ("2 days", 2), ("3 days", 3), ("1 week", 7))
                ],
            )
        if kind == "new_date":
            try:
                date = dt.date.fromisoformat(a.value or "")
            except ValueError:
                raise Ask("Which date should the trip move to?") from None
            return [ChangeRequest(kind=K.POSTPONE, new_date=date.isoformat())]
        if kind == "resume":
            index = self.first_open_day() - 1 if adjust.recorded(self.plan) else 0
            next_date = dt.date.fromisoformat(self.plan["days"][index]["date"])
            if next_date >= adjust.today():
                raise Ask(
                    f"Your plan is ready: Day {index + 1} is on {next_date:%a %d %b}. "
                    "To start it on another date, tell me the date."
                )
            return [ChangeRequest(kind=K.POSTPONE, new_date=adjust.today().isoformat())]
        if kind in ("visited", "skipped"):
            place = self.need(a.place, "Which stop?")
            mark = K.MARK_VISITED if kind == "visited" else K.MARK_SKIPPED
            return [ChangeRequest(kind=mark, place_id=place, day=a.day)]
        if kind in ("destination", "add_city", "remove_city", "start_city", "end_city"):
            city = _city_id(a.value or a.place, self.catalog)
            if not city:
                names = ", ".join(c["name"] for c in self.catalog.cities.values())
                raise Ask(f"I can plan for {names}. Which city did you mean?")
            field = {"start_city": "departure_city", "end_city": "arrival_city", "add_city": "append_city"}.get(
                kind, kind
            )
            extra = {"city_days": a.number} if kind == "add_city" and a.number else {}
            return [_settings(**{field: city}, **extra)]
        if kind == "stay_at":
            name = self.need(a.place or a.value, "Where will you stay?")
            title, lat, lon = self.point(name, self.first_open_day())
            return [ChangeRequest(kind=K.STAY, name=title, location=RouteLocation(lat=lat, lon=lon))]
        if kind == "location":
            number = self.day_now(a.day)
            if not 1 <= number <= days:
                raise Ask("Which day are you on?")
            _, lat, lon = self.point(self.need(a.place, "Where are you now?"), number)
            return [ChangeRequest(kind=K.ROUTE_LOCATION, day=number, location=RouteLocation(lat=lat, lon=lon))]
        if kind == "unsure":
            raise Ask("No problem. What would you like to change: places, dates, people, budget, hotel or transport?")
        if kind == "rain":
            return [ChangeRequest(kind=K.UPDATE_CONTEXT, day=a.day, context={"weather": "rainy"})]
        if kind == "clear_part":
            return self.clear_part(self.day_now(a.day), a.value or "afternoon")
        raise Ask("I couldn't work out that change. Could you say it another way?")


def to_changes(
    actions: list[Action | ChangeRequest], plan: dict, prefs: dict, catalog: Catalog, selected_day: int | None
) -> list[ChangeRequest]:
    converter = _Converter(plan, prefs, catalog, selected_day)
    changes: list[ChangeRequest] = []
    for action in actions:
        changes += [action] if isinstance(action, ChangeRequest) else converter.convert(action)
    if len(changes) > 10:
        raise Ask("That is a lot at once. Please send up to 10 changes at a time.")
    return changes


def rain_offer(
    changes: list[ChangeRequest], plan: dict, prefs: dict, catalog: Catalog, selected_day: int | None
) -> ReplanChatResponse | None:
    """Rain on a day with outdoor stops: offer indoor swaps rather than only noting the weather."""
    if not changes or any(c.kind != ChangeKind.UPDATE_CONTEXT or c.context.get("weather") != "rainy" for c in changes):
        return None
    number = changes[0].day or selected_day
    if not number or not 1 <= number <= len(plan["days"]):
        return None
    marked = [c if c.day else c.model_copy(update={"day": number}) for c in changes]
    converter = _Converter(plan, prefs, catalog, selected_day)
    outdoor = [s for s in adjust.stops_of(plan["days"][number - 1], plan) if s.get("outdoor")]
    swaps: list[ChangeRequest] = []
    for stop in outdoor:
        swap = ChangeRequest(kind=ChangeKind.REPLACE, place_id=stop["id"], day=number, query="indoor")
        if converter.fits([*marked, *swaps, swap]):
            swaps.append(swap)
    names = ", ".join(s["name"] for s in outdoor)
    verb = "is" if len(outdoor) == 1 else "are"
    keep = ReplanChoice(label="Keep the places, just note the rain", changes=marked)
    if not swaps:
        if not outdoor:
            return None
        city = catalog.cities[city_for_day(prefs, number)]["name"]
        later = ChangeRequest(kind=ChangeKind.POSTPONE, shift_days=1)
        choices = [keep]
        if converter.fits([later]):
            choices.append(ReplanChoice(label="Push the trip back a day", changes=[later]))
        return ReplanChatResponse(
            message=f"Rain on Day {number} affects {names}, which {verb} outdoors, and {city} has no other "
            "indoor place free to swap in. What should I do?",
            choices=choices,
        )
    swapped = [s["name"] for s in outdoor if any(c.place_id == s["id"] for c in swaps)]
    label = "Swap " + " and ".join(swapped) + (" for indoor places" if len(swapped) > 1 else " for an indoor place")
    return ReplanChatResponse(
        message=f"Rain on Day {number} affects {names}, which {verb} outdoors. Should I swap for indoor places?",
        choices=[ReplanChoice(label=label, changes=[*marked, *swaps]), keep],
    )


def rescue(
    changes: list[ChangeRequest], error: ValueError, plan: dict, prefs: dict, catalog: Catalog, selected_day: int | None
) -> ReplanChatResponse | None:
    """When a move lands on a full day, or an added place is already planned, offer the ways out
    instead of a bare refusal. The other edits of the message stay in every offer."""
    if isinstance(error, (ReplanClarification, StopLookupError)) or not changes:
        return None
    before = plan
    failed_at, text = None, ""
    for position, change in enumerate(changes):
        try:
            before, _ = apply_changes(before, prefs, [change], catalog)
        except ValueError as exc:
            failed_at, text = position, str(exc)
            break
    if failed_at is None:
        return None
    failed = changes[failed_at]
    if not (failed.kind == ChangeKind.MOVE and "no longer fit" in text) and not (
        failed.kind == ChangeKind.ADD and "already in the itinerary" in text
    ):
        return None
    converter = _Converter(before, prefs, catalog, selected_day)
    try:
        if failed.kind == ChangeKind.MOVE:
            converter.move(failed)
        else:
            day = failed.day or converter.first_open_day()
            poi = _find_poi(converter.pois(day), failed.place_id or "", [])
            if poi is None:
                return None
            converter.already_planned(poi, failed.day)
    except Ask as asked:
        reply = asked.reply
    except ValueError:
        return None
    else:
        return None
    prior, later = changes[:failed_at], changes[failed_at + 1 :]
    whole = _Converter(plan, prefs, catalog, selected_day)
    choices = [
        choice.model_copy(update={"changes": [*prior, *choice.changes, *later]})
        for choice in reply.choices
        if whole.fits([*prior, *choice.changes, *later])
    ]
    return ReplanChatResponse(message=reply.message, choices=choices)


CAN_DO = (
    "I can change this trip: add, remove or swap places, days, dates, people, budget, hotel, transport or food. "
    "What would you like?"
)


def answer(understood: Understanding, plan: dict, selected_day: int | None) -> ReplanChatResponse:
    """The app's own reply to a message that asks for no change."""
    if understood.intent == "unclear":
        return ReplanChatResponse(message="What should I change? For example a place, the dates, budget or hotel.")
    totals = plan.get("totals", {})
    if understood.intent == "question":
        if understood.about == "cost" and totals:
            left = plan.get("execution", {}).get("remaining_budget", totals.get("left", 0))
            return ReplanChatResponse(
                message=f"The plan is estimated at Rs {totals['total']:,}, with Rs {left:,} of your budget left."
            )
        number = understood.day or selected_day
        day = next((d for d in plan["days"] if d["day"] == number), None)
        if understood.about == "day" and day:
            names = [i["name"] for i in day["items"] if i["kind"] == "stop"]
            return ReplanChatResponse(
                message=f"Day {number} has " + (", ".join(names) + "." if names else "no scheduled stops.")
            )
        if understood.about == "dates":
            first, last = (dt.date.fromisoformat(plan["days"][i]["date"]) for i in (0, -1))
            return ReplanChatResponse(message=f"The trip runs {first:%a %d %b} to {last:%a %d %b}.")
        if understood.about == "hotel" and totals:
            tier = {"mid": "mid-range"}.get(totals.get("hotel"), totals.get("hotel", "budget"))
            return ReplanChatResponse(message=f"The plan counts a {tier} hotel. I can change it for you.")
    return ReplanChatResponse(message=CAN_DO)


def small_talk(text: str, plan: dict, selected_day: int | None) -> ReplanChatResponse | None:
    """Greetings and plain questions get an answer, never a change (used without the hosted model)."""
    clean = " ".join(text.lower().replace("’", "'").split())
    if SMALL_TALK.search(clean):
        return answer(Understanding(intent="chat"), plan, selected_day)
    if not re.match(r"(what|how much|how many|which|when|where)\b", clean):
        return None
    if re.search(r"\b(add|remove|change|move|set|reduce|increase|if|instead)\b", clean):
        return None
    day = int(m[1]) if (m := re.search(r"\bday\s*(\d+)\b", clean)) else None
    about = (
        "cost"
        if re.search(r"\b(cost|budget|price|money|spend|expensive|left)\b", clean)
        else "hotel"
        if re.search(r"\b(hotel|stay)\b", clean)
        else "dates"
        if re.search(r"\b(date|when)\b", clean)
        else "day"
        if day or re.search(r"\b(plan|today|stops|places|visit)\b", clean)
        else None
    )
    return answer(Understanding(intent="question", about=about, day=day), plan, selected_day) if about else None
