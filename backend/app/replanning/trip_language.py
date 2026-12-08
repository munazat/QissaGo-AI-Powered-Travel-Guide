"""Translate trip-wide requests into the same edits used by preview and apply."""

from __future__ import annotations

import re

from app.agents.intake.details import food_preference
from app.agents.intake.extractor import NUM_WORDS, Text, find_interests
from app.services.catalog import Catalog

from .contracts import ChangeKind, ChangeRequest, TripSettings
from .parser import _budget_amount, _minutes, _normalise, parse_changes

_CLAUSE = re.compile(
    r"\s*(?:;|\band then\b|\bthen\b|(?:,|\band\b)\s*(?=(?:"
    r"add|remove|drop|clear|change|move|set|make|switch|start|finish|end|increase|decrease|lower|raise|"
    r"shorten|extend|we(?:'re| are) now|i (?:now )?(?:want|prefer|have)|focus)\b))\s*",
    re.I,
)
_COUNT = r"\d+|another|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"


def _number(token: str) -> int:
    if token.isdigit():
        return int(token)
    return 1 if token == "another" else NUM_WORDS[token]


def _city(value: str, catalog: Catalog) -> str | None:
    value = value.strip(" .!?")
    for city in catalog.cities.values():
        if value in {city["id"], city["name"].lower(), *(alias.lower() for alias in city["aliases"])}:
            return city["id"]
    return None


def _trip(**settings) -> ChangeRequest:
    return ChangeRequest(kind=ChangeKind.TRIP_SETTINGS, trip=TripSettings(**settings))


def _structured(text: str, catalog: Catalog, selected_day: int | None) -> ChangeRequest | None:
    text = _normalise(text).strip(" .!?")
    if re.search(r"\b(?:don't|do not|never|rather not)\b", text):
        return None

    if origin := re.search(
        r"\b(?:change|set|switch)\s+(?:(?:my|our|the)\s+)?(?:start|starting|departure)\s+"
        r"(?:location|city|point)\s+to\s+(.+)$",
        text,
    ):
        city = _city(origin[1], catalog)
        if city:
            return _trip(departure_city=city)
        raise ValueError(
            "I understood that you want to change the departure city, but that city is not in the travel catalogue."
        )

    if re.search(r"\b(?:start|begin)\b.*\bearlier\b", text):
        day = re.search(r"\bday\s+(\d+)\b", text)
        return ChangeRequest(
            kind=ChangeKind.START_LATER,
            day=int(day[1]) if day else selected_day or 1,
            minutes=_minutes(text),
            earlier=True,
        )
    if stay := re.search(r"\b(?:spend|stay for)\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\s+(?:at|in)\s+(.+)", text):
        day = re.search(r"\bday\s+(\d+)\b", text)
        place = re.sub(r"\s+(?:on\s+)?day\s+\d+$", "", stay[3])
        duration = int(stay[1]) * (60 if stay[2].startswith("h") else 1)
        return ChangeRequest(
            kind=ChangeKind.VISIT_DURATION, day=int(day[1]) if day else None, place_id=place, visit_minutes=duration
        )

    if endpoint := re.search(
        r"\b(start|begin|finish|end)\s+(?:(?:the|my|our)\s+)?(?:(trip|day\s+\d+)\s+)?(?:at|from|in)\s+(.+)$",
        text,
    ):
        place = re.sub(r"\s+on day \d+$", "", endpoint[3]).strip()
        if not re.match(r"\d", place):
            day = re.search(r"\bday\s+(\d+)\b", text)
            start = endpoint[1] in ("start", "begin")
            if not day and (city := _city(place, catalog)):
                return _trip(**{"departure_city" if start else "arrival_city": city})
            return ChangeRequest(
                kind=ChangeKind.DAY_ENDPOINT,
                day=int(day[1]) if day else (None if endpoint[2] == "trip" else selected_day),
                endpoint="start" if start else "end",
                place_id=place,
            )

    if city_days := re.search(rf"\b(?:add|include|spend)\s+({_COUNT})\s+(?:more\s+)?days?\s+in\s+(.+)$", text):
        if target := _city(city_days[2], catalog):
            return _trip(append_city=target, city_days=_number(city_days[1]))
    if destination := re.search(
        r"\b(?:change|switch|move)\s+(?:(?:our|my|the)\s+)?(?:destination|trip|city)\s+to\s+(.+)$", text
    ):
        if target := _city(destination[1], catalog):
            return _trip(destination=target)
        raise ValueError("Choose a destination covered by the travel catalogue.")
    if city := re.search(
        r"\b(add|include|remove|drop|skip)\s+(.+?)(?:\s+(?:to|from)\s+(?:the|my|our)\s+(?:trip|route))?$", text
    ):
        if target := _city(city[2], catalog):
            return _trip(**{"append_city" if city[1] in ("add", "include") else "remove_city": target})

    if delta := re.search(
        rf"\b(add|extend(?:\s+(?:it\s+)?by)?|remove|cut)\s+({_COUNT})(?:\s+more|\s+extra)?\s+days?\b", text
    ):
        amount = _number(delta[2])
        return _trip(days_delta=amount if delta[1] in ("add", "extend", "extend by", "extend it by") else -amount)
    if re.search(r"\badd another day\b", text):
        return _trip(days_delta=1)
    if count := re.search(
        rf"\b(?:extend|change|set|make|lengthen|shorten|trim)\b[^.;]*?\b(?:to|a)\s+({_COUNT})[ -]+days?\b",
        text,
    ):
        return _trip(days=_number(count[1]))

    if delta := re.search(
        rf"\b(add|remove|drop)\s+({_COUNT})\s+(?:more\s+)?(?:people|persons?|travell?ers?|adults?)\b", text
    ):
        return _trip(group_delta=_number(delta[2]) * (1 if delta[1] == "add" else -1))
    if group := re.search(
        rf"\b(?:we(?:'re| are)(?: now)?|we(?:'ll| will) be|there (?:are(?: now)?|will be)|"
        rf"(?:change|set)\s+(?:the\s+)?(?:group size|number of people)\s+to|"
        rf"now there are|now it's)\s+({_COUNT})(?:\s+(?:of us|people|persons?|travell?ers?|adults?))?"
        rf"(?=\s*(?:$|[,.;]|\b(?:now|altogether|in total|on (?:this|the) (?:trip|getaway))\b))",
        text,
    ):
        return _trip(group_size=_number(group[1]))
    if re.search(r"\b(?:i'm|i am|i'll be|now travelling)\s+(?:going\s+|travell?ing\s+)?solo\b", text):
        return _trip(group_size=1)

    if re.search(r"\b(?:leave out|exclude|remove|skip)\s+(?:all\s+)?(?:food|meals)\b|\bonly places\b", text):
        return _trip(include_food=False)
    if re.search(r"\b(?:include|add|bring back)\s+(?:the\s+)?(?:food|meals)\b", text):
        return _trip(include_food=True)
    if match := re.search(r"\b(?:change|switch|set)\s+(?:(?:my|our|the)\s+)?food(?: preference)?\s+to\s+(.+)$", text):
        if food := food_preference("i prefer " + match[1]):
            return _trip(food_pref=food)
    if re.search(r"\b(?:prefer|like|want|try)\b.*\b(?:food|cuisine)\b", text):
        if food := food_preference(text):
            return _trip(food_pref=food)
    if re.search(r"\b(?:focus on|prefer|instead|more interested in|change (?:my |the )?interests)\b", text):
        interests, _ = find_interests(Text(text), catalog)
        if interests:
            return _trip(interests=interests)

    overall_limit = re.search(r"\b(?:cap|limit|keep)\b.*\b(?:trip|getaway|budget|total|spending)\b", text)
    if overall_limit and not re.search(r"\b(?:remaining|left|per (?:person|day|night)|food|hotel)\b", text):
        if amount := _budget_amount(text):
            return _trip(budget=amount)
    if "budget" in text and (amount := _budget_amount(text)) is not None:
        if relative := re.search(r"\b(increase|raise|add to|decrease|reduce|lower|cut)\b.*\bby\b", text):
            return _trip(budget_delta=-amount if relative[1] in ("decrease", "reduce", "lower", "cut") else amount)
        if re.search(r"\b(?:total|overall|trip budget|cap)\b", text) or re.search(
            r"\bbudget\s+(?:to|is now|is|of)\b", text
        ):
            if not re.search(r"\b(?:remaining|left)\b", text):
                return _trip(budget=amount)
    return None


def itinerary_changes(text: str, catalog: Catalog, selected_day: int | None = None) -> list[ChangeRequest]:
    normal = _normalise(text).strip(" .!?")
    if bulk := re.fullmatch(
        r"(?:please )?(remove|clear|skip)\s+(?:(?:the|upcoming|all)\s+)*(stops\s+(?:on|for)\s+)?days\s+(\d+(?:\s*(?:,|and|&)\s*\d+)+)",
        normal,
    ):
        days = sorted({int(number) for number in re.findall(r"\d+", bulk[3])}, reverse=True)
        if len(days) > 10:
            raise ValueError("Send up to 10 changes at a time.")
        kind = ChangeKind.CLEAR_STOPS if bulk[2] or bulk[1] in ("clear", "skip") else ChangeKind.SHORTEN_TRIP
        return [ChangeRequest(kind=kind, day=day) for day in days]
    single_name = any(
        " and " in (name := _normalise(place["name"])) and name in normal
        for places in catalog.pois_by_city.values()
        for place in places
    )
    if not single_name and (multi := re.fullmatch(r"(?:please )?remove\s+(.+?)\s+(?:and|&)\s+(.+)", normal)):
        first, second = multi.groups()
        if re.search(r"\bday\s+\d+\b", first + " " + second) and not re.match(r"remove\b", second):
            if not re.match(r"(?:add|clear|move|set|start|end|change|shorten|increase|decrease|extend|we|i)\b", second):
                later_day = re.search(r"\bday\s+(\d+)\b", second)
                first_is_dated = re.search(r"\bday\s+\d+\b", first)
                if later_day and not first_is_dated:
                    first += f" on day {later_day[1]}"
                return parse_changes(f"remove {first}; remove {second}", selected_day=selected_day)
    parts = [part for part in _CLAUSE.split(text) if part.strip()]
    structured = [_structured(part, catalog, selected_day) for part in parts]
    if not any(structured):
        return parse_changes(text, selected_day=selected_day)
    result = [
        change
        for part, edit in zip(parts, structured, strict=True)
        for change in ([edit] if edit else parse_changes(part, selected_day=selected_day))
    ]
    if len(result) > 10:
        raise ValueError("Send up to 10 changes at a time.")
    return result
