from __future__ import annotations

import re

from .contracts import ChangeKind, ChangeRequest


class UnsupportedReplanWording(ValueError):
    """The request cannot be interpreted by the deterministic parser."""


EXAMPLES = '"Remove Lahore Fort", "Move Badshahi Mosque to day 2" or "Do not include fuel"'
NOT_UNDERSTOOD = f"I did not understand which change you want. Try: {EXAMPLES}."
_NO = r"(?:do not|don'?t|dont|no|without|remove|exclude|leave out|drop|take out|stop counting|not)"
_YES = r"(?:include|add|count|put back|with)"
_COSTS = (
    ("include_fuel", r"\bfuel\b|\bpetrol\b|\bdiesel\b"),
    ("include_travel", r"\btravel(?:ling)?(?: cost)?\b|\btrip there\b|\broad trip\b|\bjourney\b"),
    ("include_stay", r"\bhotels?(?: cost| costs| price)\b|\bhotels? from the (?:total|cost)\b|\bnight stays?\b"),
)
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "first": 1, "second": 2, "third": 3}
_ACTION_WORDS = r"add|include|visit|find|recommend|remove|delete|skip|clear|visited|move|shift|relocate|start|delay|shorten|reduce|make"


def parse_change(text: str) -> ChangeRequest:
    changes = parse_changes(text)
    if len(changes) != 1:
        raise ValueError("This request contains multiple changes. Use parse_changes instead.")
    return changes[0]


def cost_change(text: str) -> ChangeRequest | None:
    """ "Do not include fuel", "remove travel cost", "include hotels cost": what the total counts.
    Read before _normalise, which turns "do not include" into "remove a place"."""
    value = " ".join(text.lower().replace("’", "'").split())
    found: dict[str, str | int | float | bool] = {}
    for key, words in _COSTS:
        m = re.search(words, value)
        if not m:
            continue
        before = value[: m.start()]
        if re.search(rf"\b{_NO}\b[^.;]*$", before):
            found[key] = False
        elif re.search(rf"\b{_YES}\b[^.;]*$", before):
            found[key] = True
    return ChangeRequest(kind=ChangeKind.UPDATE_COSTS, context=found) if found else None


def parse_changes(text: str) -> list[ChangeRequest]:
    cost = cost_change(text or "")
    if cost:
        return [cost]
    value = _normalise(text)
    if not value:
        raise ValueError("Please describe what should change.")
    parts = [part.strip() for part in re.split(r"\s*(?:;|\band then\b|\bthen\b)\s*", value) if part.strip()]
    changes: list[ChangeRequest] = []
    for part in parts:
        changes.extend(_parse_part(part))
    if len(changes) > 10:
        raise ValueError("Send up to 10 changes at a time.")
    if not changes:
        raise UnsupportedReplanWording(NOT_UNDERSTOOD)
    return changes


def _parse_part(value: str) -> list[ChangeRequest]:
    day = _day(value, r"\b(?:day|on)\s*(-?\d+)\b")
    target = _day(value, r"\b(?:to|into|for)\s*day\s*(-?\d+)\b")
    context = _context(value)
    has_action = re.search(
        r"\b(?:add|include|visit|find|recommend|replace|remove|delete|skip|move|shift|relocate|start|visited|shorten|reduce|make)\b"
        r"|\bclear\s+(?:(?:all|the|remaining|upcoming)\s+)*(?:day|stops|places)\b",
        value,
    )
    if context and not has_action:
        return [ChangeRequest(kind=ChangeKind.UPDATE_CONTEXT, day=day, context=context)]
    chunks = [
        chunk.strip() for chunk in re.split(rf"\s*(?:,|\band\b)\s*(?=(?:{_ACTION_WORDS})\b)", value) if chunk.strip()
    ]
    if len(chunks) > 1:
        return [change for chunk in chunks for change in _parse_part(chunk)]
    if re.search(
        r"\b(?:do not|don'?t|never|rather not)\s+(?:remove|delete|skip|clear|add|move|shorten|reduce)\b", value
    ):
        raise ValueError("I’ll keep those stops as scheduled. Tell me which change you do want to make.")
    if match := re.search(r"\b(?:shorten|reduce|remove|make)\b[^.;]*?\b(?:to|just|only)\s+(\d+)\s+days?\b", value):
        return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP, days_to_keep=int(match[1]))]
    if re.search(r"\b(?:remove|delete|skip)\s+(?:the\s+)?(?:last|final)\s+day\b", value):
        return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP)]
    if re.search(r"\b(?:budget|money|funds|cash|left)\b", value) and re.search(
        r"\b(?:have|remaining|reduce|lower|increase|raise|set)\b", value
    ):
        amount = _budget_amount(value)
        if amount is None:
            raise ValueError("How much budget do you have left?")
        return [ChangeRequest(kind=ChangeKind.UPDATE_BUDGET, budget_amount=amount)]
    if "start later" in value or "later start" in value or "delay" in value or "start at" in value:
        return [ChangeRequest(kind=ChangeKind.START_LATER, day=day or 1, minutes=_minutes(value))]
    if re.search(r"\b(?:move|shift|relocate|change)\b", value):
        place = _place(value)
        if not target:
            raise ValueError("Which day should I move that stop to?")
        return [ChangeRequest(kind=ChangeKind.MOVE, place_id=place, day=day, target_day=target)]
    if re.search(r"\b(?:already visited|visited)\b", value):
        ordinals = _ordinals(value)
        if ordinals:
            return [ChangeRequest(kind=ChangeKind.MARK_VISITED, place_id=ordinal, day=day) for ordinal in ordinals]
        place = _place(value)
        if not place:
            raise ValueError("Which stop should I mark as visited?")
        return [ChangeRequest(kind=ChangeKind.MARK_VISITED, place_id=place, day=day)]
    if match := re.search(r"\b(?:remove|delete|skip|clear)\s+(?:the\s+)?day\s+-?\d+\s*[.!]?$", value):
        if match.group().startswith("clear"):
            return [ChangeRequest(kind=ChangeKind.CLEAR_STOPS, day=day)]
        return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP, day=day)]
    if re.search(r"\b(?:remove|delete|skip|clear)\s+(?:(?:all|the|remaining|upcoming)\s+)*(?:places|stops)\b", value):
        return [ChangeRequest(kind=ChangeKind.CLEAR_STOPS, day=day)]
    if re.search(r"\b(?:remove|delete|skip)\b", value):
        place = _place(value)
        return [ChangeRequest(kind=ChangeKind.REMOVE, place_id=place, day=day)]
    if re.search(r"\b(?:add|include|visit|find|recommend|replace)\b", value):
        place = _topic(value) or _place(value)
        if not place:
            raise ValueError("What place or type of place should I add?")
        return [ChangeRequest(kind=ChangeKind.ADD, place_id=place, day=day or 1, context=context)]
    raise UnsupportedReplanWording(NOT_UNDERSTOOD)


def _context(text: str) -> dict[str, str | int | float | bool]:
    context: dict[str, str | int | float | bool] = {}
    if re.search(r"\b(?:rain|raining|rainy|storm|wet)\b", text):
        context["weather"] = "rainy"
    elif re.search(r"\b(?:sunny|clear|hot|heat)\b", text):
        context["weather"] = "clear"
    if re.search(r"\b(?:tired|exhausted|fatigued|low energy|need a break)\b", text):
        context["fatigue"] = "high"
    if re.search(r"\b(?:wheelchair|wheel chair|accessible|accessibility|avoid stairs)\b", text):
        context["accessibility"] = "step_free"
    if re.search(r"\b(?:nearby|near me|close by|close to me)\b", text):
        context["max_distance_km"] = 3.0
    distance = re.search(r"\b(?:within|under|less than)\s+(\d+(?:\.\d+)?)\s*km\b", text)
    if distance:
        context["max_distance_km"] = float(distance.group(1))
    time_match = re.search(r"\b(?:current time is|it is|it's|at)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", text)
    if time_match:
        hour = int(time_match.group(1))
        minute = int(time_match.group(2) or 0)
        meridiem = time_match.group(3)
        if minute > 59 or (meridiem and not 1 <= hour <= 12) or hour > 23:
            raise ValueError("Enter a valid time, such as 14:30 or 2:30 pm.")
        if meridiem:
            hour = hour % 12 + (12 if meridiem == "pm" else 0)
        context["current_time"] = f"{hour:02d}:{minute:02d}"
    elif re.search(r"\b(?:running late|behind schedule|we are late)\b", text):
        context["time_status"] = "late"
    return context


def _day(text: str, pattern: str) -> int | None:
    match = re.search(pattern, text)
    if not match:
        return None
    day = int(match.group(1))
    if day < 1:
        raise ValueError("Day numbers start at 1.")
    return day


def _minutes(text: str) -> int:
    match = re.search(r"(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", text)
    if not match:
        return 60
    amount = int(match.group(1))
    return amount * 60 if match.group(2).startswith("h") else amount


def _budget_amount(text: str) -> int | None:
    match = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakh|lac)?", text)
    if not match:
        return None
    amount = float(match.group(1).replace(",", ""))
    multiplier = {"k": 1_000, "thousand": 1_000, "lakh": 100_000, "lac": 100_000}.get(match.group(2), 1)
    return round(amount * multiplier)


def _ordinals(text: str) -> list[str]:
    match = re.search(r"\b(first|second|third)\s+(two|three)\b|\b(first|second|third)\b", text)
    if not match:
        return []
    start = match.group(1) or match.group(3)
    count = int({"two": 2, "three": 3}.get(match.group(2), 1))
    names = ["first", "second", "third"]
    start_index = names.index(start)
    return names[start_index : start_index + count]


def _place(text: str) -> str | None:
    match = re.search(
        r"\b(?:add|include|visit|visited|find|recommend|replace|remove|delete|skip|move|shift|relocate)\b\s+(.+)",
        text,
    )
    if not match:
        return None
    value = re.split(
        r"(?:^|\s+)(?:(?:on|to|into|for|in|from)\s+)?(?:the\s+)?day\s+-?\d+\b",
        match.group(1),
        maxsplit=1,
    )[0]
    value = re.sub(r"^(?:the|a|an)\s+", "", value)
    value = re.sub(r"^(?:place|stop)\s+", "", value).strip(" ,.!?")
    return value if value and value not in {"place", "stop", "it", "this", "this place", "this stop"} else None


def _topic(text: str) -> str | None:
    if place := _place(text):
        if not re.fullmatch(
            r"(?:(?:nearby|cultural|culture|historical|history|museum|indoor|nature|food|shopping)\s+)*"
            r"(?:place|places|stop|stops|cultural|culture|historical|history|museum|indoor|nature|food|shopping)",
            place,
        ):
            return None
    for topic in ("cultural", "culture", "historical", "history", "museum", "indoor", "nature", "food", "shopping"):
        if re.search(rf"\b{topic}\b", text):
            return topic
    return None


def _normalise(text: str) -> str:
    value = re.sub(r"[^\w\s,;:.'-]", " ", text.lower().replace("’", "'"))
    value = re.sub(
        r"\b(?:rather not|don'?t want to|do not want to|don'?t|do not)\s+(?:visit|include)\b", "remove", value
    )
    value = re.sub(r"\b(?:drop|cut|leave out|get rid of)\b", "remove", value)
    value = re.sub(r"\btake (.+?) (?:off|out of)\b", r"remove \1 from", value)
    value = re.sub(r"\b(?:push back|postpone)\s+(?:the\s+)?(?:start|morning)\b", "start later", value)
    words = "|".join(_NUMBER_WORDS)
    value = re.sub(rf"\bday\s+({words})\b", lambda m: f"day {_NUMBER_WORDS[m[1]]}", value)
    value = re.sub(r"\b(first|second|third)\s+day\b", lambda m: f"day {_NUMBER_WORDS[m[1]]}", value)
    value = re.sub(rf"\b({words})(?=\s+days?\b)", lambda m: str(_NUMBER_WORDS[m[1]]), value)
    value = re.sub(r"\s+", " ", value).strip()
    return value
