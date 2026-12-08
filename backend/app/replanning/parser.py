from __future__ import annotations

import re

from .contracts import ChangeKind, ChangeRequest


class UnsupportedReplanWording(ValueError):
    """The request cannot be interpreted by the deterministic parser."""


NOT_UNDERSTOOD = "I couldn’t identify the edit you wanted. Your itinerary hasn’t changed."
_NO = r"(?:do not|don'?t|dont|no|without|remove|exclude|leave out|drop|take out|stop counting|not)"
_YES = r"(?:include|add|count|put back|with)"
_COSTS = (
    ("include_fuel", r"\bfuel\b|\bpetrol\b|\bdiesel\b"),
    ("include_travel", r"\btravel(?:ling)?(?: cost)?\b|\btrip there\b|\broad trip\b|\bjourney\b"),
    ("include_stay", r"\bhotels?(?: cost| costs| price)\b|\bhotels? from the (?:total|cost)\b|\bnight stays?\b"),
)
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "first": 1, "second": 2, "third": 3}
_ACTION_WORDS = r"add|include|visit|find|recommend|remove|delete|skip|clear|visited|move|shift|relocate|replace|swap|start|delay|shorten|reduce|make"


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


def parse_changes(text: str, *, selected_day: int | None = None) -> list[ChangeRequest]:
    value = _normalise(text)
    if not value:
        raise ValueError("Please describe what should change.")
    changes: list[ChangeRequest] = []
    for part in re.split(r"\s*(?:;|\band then\b|\bthen\b)\s*", text, flags=re.I):
        if part.strip():
            cost = cost_change(part)
            changes.extend([cost] if cost else _parse_part(_normalise(part), selected_day))
    if len(changes) > 10:
        raise ValueError("Send up to 10 changes at a time.")
    if not changes:
        raise UnsupportedReplanWording(NOT_UNDERSTOOD)
    return changes


def _parse_part(value: str, selected_day: int | None = None) -> list[ChangeRequest]:
    day = _day(value, r"\b(?:day|on)\s*(-?\d+)\b")
    target = _day(value, r"\b(?:to|into|for)\s*day\s*(-?\d+)\b")
    context = _context(value)
    has_action = re.search(
        r"\b(?:add|include|visit|find|recommend|replace|swap|remove|delete|skip|move|shift|relocate|start|begin|visited|shorten|reduce|make)\b"
        r"|\bclear\s+(?:(?:all|the|remaining|upcoming)\s+)*(?:day|stops|places)\b",
        value,
    )
    if context and not has_action:
        return [ChangeRequest(kind=ChangeKind.UPDATE_CONTEXT, day=day or selected_day, context=context)]
    chunks = [
        chunk.strip() for chunk in re.split(rf"\s*(?:,|\band\b)\s*(?=(?:{_ACTION_WORDS})\b)", value) if chunk.strip()
    ]
    if len(chunks) > 1:
        return [change for chunk in chunks for change in _parse_part(chunk, selected_day)]
    if re.search(
        r"\b(?:do not|don'?t|never|rather not)\s+(?:remove|delete|skip|clear|add|move|shorten|reduce)\b", value
    ):
        raise ValueError("I’ll keep those stops as scheduled. Tell me which change you do want to make.")
    for pattern in (
        r"\b(?:shorten|reduce|remove|make|bring|cut|trim|condense)\b[^.;]*?\b(?:to|just|only|a)\s+(\d+)[ -]+days?\b",
        r"\b(?:only have|have time for|can only (?:stay|do)|keep|just|only)\s+(?:time for\s+)?(\d+)[ -]+days?\b",
        r"\b(?:end|finish|wrap up|head(?:ing)? home|leave)\b[^.;]*?\b(?:after|on|at)\s+(?:the\s+)?day\s+(\d+)\b",
    ):
        if match := re.search(pattern, value):
            return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP, days_to_keep=int(match[1]))]
    if re.search(
        r"\b(?:remove|delete|skip)\s+(?:the\s+)?(?:last|final)\s+day\b|\b(?:one|1)\s+day\s+(?:less|shorter)\b", value
    ):
        return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP)]
    if "shorten" in value or re.search(r"\b(?:shorter trip|fewer days)\b", value):
        raise UnsupportedReplanWording("How many days would you like to keep?")
    if re.search(r"\b(?:budget|money|funds|cash|left|wallet|pkr|rupees)\b", value) and re.search(
        r"\b(?:have|remaining|reduce|lower|increase|raise|set|spend|wallet)\b", value
    ):
        amount = _budget_amount(value)
        if amount is None:
            raise ValueError("How much budget do you have left?")
        return [ChangeRequest(kind=ChangeKind.UPDATE_BUDGET, budget_amount=amount)]
    if re.search(r"\b(?:start|begin)(?:\s+(?:on\s+)?day\s+\d+)?\s+at\b", value) and context.get("current_time"):
        return [
            ChangeRequest(kind=ChangeKind.START_LATER, day=day or selected_day or 1, start_time=context["current_time"])
        ]
    if "start later" in value or "later start" in value or "delay" in value:
        return [ChangeRequest(kind=ChangeKind.START_LATER, day=day or selected_day or 1, minutes=_minutes(value))]
    if swap := re.search(r"\b(?:replace|swap|substitute)\s+(.+?)\s+(?:with|for)\s+(.+)", value):
        source = _place("remove " + swap[1])
        destination = _topic(swap[2]) or _place("add " + swap[2])
        if source and destination:
            edit_day = day or selected_day or 1
            return [
                ChangeRequest(kind=ChangeKind.REMOVE, place_id=source, day=edit_day),
                ChangeRequest(kind=ChangeKind.ADD, place_id=destination, day=edit_day, context=context),
            ]
    if re.search(r"\b(?:move|shift|relocate|change)\b", value):
        place = _place(value)
        if not target:
            raise ValueError("Which day should I move that stop to?")
        source_text = re.sub(r"\b(?:to|into|for)\s*day\s*\d+\b", "", value)
        source = _day(source_text, r"\bday\s*(\d+)\b")
        return [ChangeRequest(kind=ChangeKind.MOVE, place_id=place, day=source, target_day=target)]
    if re.search(r"\b(?:visited|skipped|mark\b.*\b(?:visited|skipped))\b", value):
        kind = ChangeKind.MARK_SKIPPED if re.search(r"\bskipped\b", value) else ChangeKind.MARK_VISITED
        ordinals = _ordinals(value)
        if ordinals:
            return [ChangeRequest(kind=kind, place_id=ordinal, day=day) for ordinal in ordinals]
        place = _place(value)
        if match := re.search(r"\bmark\s+(.+?)\s+(?:as\s+)?(?:visited|skipped)\b", value):
            place = _place("remove " + match[1])
        if not place:
            raise ValueError("Which stop are you referring to?")
        return [ChangeRequest(kind=kind, place_id=place, day=day)]
    if match := re.search(r"\b(?:remove|delete|skip|clear)\s+(?:the\s+)?day\s+-?\d+\s*[.!]?$", value):
        if match.group().startswith("clear"):
            return [ChangeRequest(kind=ChangeKind.CLEAR_STOPS, day=day)]
        return [ChangeRequest(kind=ChangeKind.SHORTEN_TRIP, day=day)]
    if re.search(r"\b(?:remove|delete|skip|clear)\s+(?:(?:all|the|remaining|upcoming)\s+)*(?:places|stops)\b", value):
        return [ChangeRequest(kind=ChangeKind.CLEAR_STOPS, day=day or selected_day)]
    if re.search(r"\b(?:remove|delete|skip)\b", value):
        place = _place(value)
        return [ChangeRequest(kind=ChangeKind.REMOVE, place_id=place, day=day)]
    if re.search(r"\b(?:add|include|visit|find|recommend|replace)\b", value):
        generic_request = re.sub(r"\s+(?:on\s+)?day\s+\d+$", "", value).strip()
        generic_place = re.fullmatch(
            r"(?:(?:please|can you|could you|can we|could we)\s+)?"
            r"(?:add|include|visit|find|recommend)\s+"
            r"(?:(?:one more|one extra|another|an additional|additional|a new|a|an|any)\s+)?"
            r"(?:place|stop|spot|activity|sight|attraction)(?:\s+to visit)?"
            r"|(?:add|include|visit|find|recommend)\s+(?:somewhere(?: new)?|anywhere)(?:\s+to visit)?",
            generic_request,
        )
        place = "any" if generic_place else (_topic(value) or _place(value))
        if place and re.fullmatch(
            r"(?:(?:one more|another|an additional|any|a new|one extra)\s+)?"
            r"(?:place|stop|spot|activity)(?: to visit)?",
            place,
        ):
            place = "any"
        if place and re.fullmatch(r"(?:somewhere(?: new)?|anywhere)(?: to visit)?", place):
            place = "any"
        if not place:
            raise ValueError("What place or type of place should I add?")
        return [ChangeRequest(kind=ChangeKind.ADD, place_id=place, day=day or selected_day or 1, context=context)]
    raise UnsupportedReplanWording(NOT_UNDERSTOOD)


def _context(text: str) -> dict[str, str | int | float | bool]:
    context: dict[str, str | int | float | bool] = {}
    if re.search(r"\b(?:rain|raining|rainy|pouring|downpour|storm|wet)\b", text):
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
        return 30 if "half an hour" in text else 60
    amount = int(match.group(1))
    return amount * 60 if match.group(2).startswith("h") else amount


def _budget_amount(text: str) -> int | None:
    text = re.sub(r"\bday\s+\d+\b", "", text)
    match = re.search(r"(?<!\w)(-?\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakh|lac)?", text)
    if not match:
        return _spoken_amount(text)
    amount = float(match.group(1).replace(",", ""))
    multiplier = {"k": 1_000, "thousand": 1_000, "lakh": 100_000, "lac": 100_000}.get(match.group(2), 1)
    return round(amount * multiplier)


def _spoken_amount(text: str) -> int | None:
    units = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
    tens = "twenty thirty forty fifty sixty seventy eighty ninety"
    values = {word: n for n, word in enumerate(units.split())}
    values.update({word: n * 10 for n, word in enumerate(tens.split(), 2)})
    scales = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lac": 100_000}
    vocabulary = "|".join([*values, *scales])
    number = re.search(rf"\b(?:{vocabulary})(?:[ -]+(?:and[ -]+)?(?:{vocabulary}))*\b", text)
    if number is None:
        return None
    total = group = 0
    for word in re.findall(r"[a-z]+", number[0]):
        if word in values:
            group += values[word]
        elif word == "hundred":
            group = (group or 1) * 100
        elif word in scales:
            total += (group or 1) * scales[word]
            group = 0
    direction = -1 if re.search(r"\b(?:minus|negative)\s*$", text[: number.start()]) else 1
    return direction * (total + group)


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
        r"\b(?:add|include|visit|visited|skipped|find|recommend|replace|swap|remove|delete|skip|move|shift|relocate)\b\s+(.+)",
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
    value = re.sub(
        r"(?:[,\s]+(?:please|thanks|if possible|from (?:my|the) (?:trip|plan|itinerary)))+[.!?]*$", "", value
    )
    value = re.sub(r"\s+(?:stop|place)$", "", value)
    value = {"1st": "first", "2nd": "second", "3rd": "third"}.get(value, value)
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
    value = re.sub(r"[^\w\s,;:.#'-]", " ", text.lower().replace("’", "'"))
    value = re.sub(
        r"\b(?:rather not|don'?t want to|do not want to|don'?t|do not)\s+(?:visit|include)\b", "remove", value
    )
    value = re.sub(r"\b(?:drop|leave out|get rid of|do without|take out|scratch|cross out|pass on)\b", "remove", value)
    value = re.sub(r"\bcut\b(?![^.;]*\bto\s+(?:\w+)[ -]+days?\b)", "remove", value)
    value = re.sub(r"\b(?:let'?s|can we|could we|could you|can you)\s+not\s+(?:go to|visit|do)\b", "remove", value)
    value = re.sub(r"\bday\s*#\s*(\d+)\b", r"day \1", value)
    value = re.sub(r"\b(\d+)(?:st|nd|rd|th)\s+day\b", r"day \1", value)
    value = re.sub(r"\bstart\b(?!\s+(?:at|later))([^.;]*?)\s+later\b", r"start later\1", value)
    value = re.sub(r"\btake (.+?) (?:off|out)(?:\s+of|\s+from)?\b", r"remove \1", value)
    value = re.sub(r"\bgive (.+?) a miss\b", r"remove \1", value)
    value = re.sub(r"\ba single day\b", "1 day", value)
    value = re.sub(r"\b(?:push back|postpone)\s+(?:the\s+)?(?:start|morning)\b", "start later", value)
    words = "|".join(_NUMBER_WORDS)
    value = re.sub(rf"\bday\s+({words})\b", lambda m: f"day {_NUMBER_WORDS[m[1]]}", value)
    value = re.sub(r"\b(first|second|third)\s+day\b", lambda m: f"day {_NUMBER_WORDS[m[1]]}", value)
    value = re.sub(rf"\b({words})(?=[ -]+days?\b)", lambda m: str(_NUMBER_WORDS[m[1]]), value)
    value = re.sub(r"\s+", " ", value).strip()
    return value
