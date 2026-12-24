"""Conversation manager: one chat turn = extract -> merge -> check -> reply.

It is a pure function (no database), so it is easy to test. The API stores the
returned preferences and messages in PostgreSQL.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from app.schemas.preferences import MAX_DAYS, TripPreferences
from app.services import location, osm
from app.services.catalog import Catalog
from app.services.llm import LLM

from . import details
from .clarifier import ask, money, next_question, summary
from .extractor import QUESTION, SMALL_TALK, Text, extract, extract_rules, find_city, normalise

LOCATION_KEYS = ("current_city", "current_lat", "current_lon")
FEWER_DAYS = re.compile(r"\b(fewer days|less days|shorter( trip)?|reduce (the )?days)\b")
ASK_RECOMMEND = re.compile(
    r"\b(what (do|would) you (recommend|suggest)|recommend (something|me|one|a)|any (suggestions?|ideas?)|"
    r"you (choose|pick|decide)|what should i (choose|pick|do|see)|suggest (something|one|a)|not sure)\b"
)
NEW_PLAN = re.compile(
    r"\b(new (plan|trip|chat)|another (plan|trip)|start (again|over)|plan (another|a new)|different trip)\b"
)
CHOICE_KEYS = ("include_travel", "include_fuel", "include_stay", "include_food", "fuel_type")


def wants_new_plan(text: str | None) -> bool:
    """ "I want a new plan for Hunza" after a plan: start a new chat (A10)."""
    return bool(text and NEW_PLAN.search(text.lower()))


def recommend(prefs: TripPreferences, field_name: str, cat: Catalog) -> tuple[str, list[str]]:
    """A suggestion from the catalog for the question being asked, never a bare "not understood" (A11)."""
    with_places = [cid for cid in cat.cities if cat.pois(cid)]
    if field_name == "city" or prefs.city not in cat.cities:
        if prefs.current_lat is not None and prefs.current_lon is not None:
            near = details.nearest_cities(cat, prefs.current_lat, prefs.current_lon, {prefs.current_city or ""})
            order = [c["id"] for c in near if c["id"] in with_places]
        else:
            order = sorted(with_places, key=lambda c: -len(cat.pois(c)))
        if not order:
            return "Which city would you like to visit?", []
        best = cat.cities[order[0]]
        top = sorted(cat.pois(best["id"]), key=lambda p: -p["priority"])[:2]
        sights = " and ".join(p["name"] for p in top)
        return (
            f"I recommend {best['name']}: {len(cat.pois(best['id']))} places to see, like {sights}. "
            f"Shall I plan {best['name']}?",
            [cat.cities[c]["name"] for c in order[:4]],
        )
    name, pois = cat.cities[prefs.city]["name"], cat.pois(prefs.city)
    if field_name == "interests":
        common = [t for t, _ in Counter(t for p in pois for t in p["tags"]).most_common(3) if t in cat.interests]
        labels = [cat.interests[t]["label"] for t in common]
        return (
            f"In {name} the most to see is {', '.join(label.lower() for label in labels)}. Pick some, or say anything.",
            labels + ["Anything"],
        )
    if field_name == "days":
        must = sum(1 for p in pois if p["priority"] == 3) or len(pois) // 2
        n = max(1, min(5, math.ceil(must / 3)))
        text = f"{n} {'day covers' if n == 1 else 'days cover'} the main places in {name}. How many days?"
        return text, [f"{n} {'day' if n == 1 else 'days'}", f"{n + 1} days"]
    q = ask(field_name, prefs, cat)
    if field_name == "budget" and len(q.suggestions) >= 2:
        return f"For this trip I suggest about {q.suggestions[1]}. " + q.text, q.suggestions
    if q.suggestions:
        return f"I suggest {q.suggestions[0]}. " + q.text, q.suggestions
    return "I can suggest a city, places to see or a budget. " + q.text, q.suggestions


@dataclass
class Turn:
    preferences: TripPreferences
    reply: str
    suggestions: list[str] = field(default_factory=list)
    awaiting: str = ""
    ready: bool = False
    action: str = ""  # "generate" when the user confirmed
    extracted: dict = field(default_factory=dict)


def greeting(name: str, cat: Catalog, lat: float | None = None, lon: float | None = None) -> Turn:
    """First message. With the device location it says where the user is and lists the nearest cities first."""
    first = (name or "").split(" ")[0]
    prefs = TripPreferences()
    hello = f"Hi {first}. " if first else "Hi. "
    text = "Tell me about your trip, or start with the city."
    if lat is not None and lon is not None:
        prefs.current_lat, prefs.current_lon = lat, lon
        here = location.describe(cat, lat, lon)
        if here["in_city"]:
            prefs.current_city = here["city_id"]
            text = f"You are in {here['city_name']}. Plan a trip here, or somewhere else?"
        elif here["city_id"]:
            text = f"You are near {here['city_name']}. Where would you like to go?"
    q = ask("city", prefs, cat)
    return Turn(prefs, hello + text, q.suggestions, "city")


def apply_patch(prefs: TripPreferences, patch: dict) -> list[str]:
    changed = []
    for key, value in patch.items():
        if value is None:
            continue
        setattr(prefs, key, value)
        if key not in LOCATION_KEYS:  # the device location is background, not an answer
            changed.append(key)
        if key == "interests":
            prefs.interests_answered = True
        if key == "group_type" and value in ("solo", "couple"):
            prefs.group_size = 1 if value == "solo" else 2
        if key == "city":
            reset_place(prefs)
        if key == "home_city":
            prefs.start_answered = True
        if key == "travel_mode":
            prefs.travel_mode_answered = True
        if key == "budget":
            prefs.budget_each = None  # a tapped amount is the total
    if prefs.budget_each and "budget" not in changed and {"group_size", "group_type"} & set(changed):
        prefs.budget = prefs.budget_each * prefs.size()
    return changed


def reset_place(prefs: TripPreferences) -> None:
    """A new destination: places, hotel and start answers belonged to the old one."""
    prefs.excluded_places = []
    prefs.preferred_places = []
    prefs.stay_name = prefs.stay_lat = prefs.stay_lon = None
    prefs.stay_answered = prefs.start_answered = prefs.more_answered = False


def merge(prefs: TripPreferences, found: dict) -> list[str]:
    """Apply what the extractor found. Returns the names of fields that changed."""
    changed = []
    if "city" in found and found["city"] != prefs.city:
        prefs.city = found["city"]
        reset_place(prefs)
        changed.append("city")
    if "start_date" in found:
        prefs.start_date = found["start_date"]
        changed.append("start_date")
    if "days" in found:
        prefs.days = max(1, min(MAX_DAYS, found["days"]))
        changed.append("days")
        if found["days"] > MAX_DAYS:
            changed.append("days_capped")
    elif found.get("weekend") and prefs.days is None:
        prefs.days = 2
        changed.append("days")
    if "group_type" in found:
        gt = found["group_type"]
        if gt in ("family", "friends") and prefs.group_type in ("solo", "couple") and "group_size" not in found:
            prefs.group_size = None  # old size belonged to the old group type
        prefs.group_type = gt
        if gt == "solo":
            prefs.group_size = found.get("group_size", 1)
        if gt == "couple":
            prefs.group_size = found.get("group_size", 2)
        changed.append("group_type")
    if "group_size" in found:
        prefs.group_size = found["group_size"]
        changed.append("group_size")
        if found["group_size"] == 1 and "group_type" not in found:
            prefs.group_type = "solo"
    if "budget" in found:
        budget = found["budget"]
        prefs.budget_each = budget if found.get("budget_per_person") else None
        if prefs.budget_each:
            budget *= prefs.size()
        prefs.budget = budget
        changed.append("budget")
    elif prefs.budget_each and ("group_size" in changed or "group_type" in changed):
        prefs.budget = prefs.budget_each * prefs.size()
        changed.append("budget")
    if found.get("exclusions"):
        prefs.exclusions = sorted(set(prefs.exclusions) | set(found["exclusions"]))
        prefs.interests = [i for i in prefs.interests if i not in prefs.exclusions]
        changed.append("exclusions")
    if found.get("interests"):
        new = [i for i in found["interests"] if i not in found.get("exclusions", [])]
        prefs.exclusions = [e for e in prefs.exclusions if e not in new]
        prefs.interests = list(dict.fromkeys(prefs.interests + new))
        changed.append("interests")
    if found.get("interests_answered") and not prefs.interests_answered:
        prefs.interests_answered = True
        changed.append("interests_answered")  # "anything" is an answer, not a miss
    if found.get("preferred_places"):
        preferred = set(found["preferred_places"]) - set(found.get("excluded_places", []))
        prefs.preferred_places = sorted(set(prefs.preferred_places) | preferred)
        prefs.excluded_places = [place for place in prefs.excluded_places if place not in preferred]
        changed.append("preferred_places")
    if found.get("excluded_places"):
        prefs.preferred_places = [place for place in prefs.preferred_places if place not in found["excluded_places"]]
        prefs.excluded_places = sorted(set(prefs.excluded_places) | set(found["excluded_places"]))
        changed.append("excluded_places")
    if found.get("needs"):
        prefs.needs = sorted(set(prefs.needs) | set(found["needs"]))
        changed.append("needs")
        if "elderly" in found["needs"] and "pace" not in found:
            prefs.pace = "relaxed"
    if "pace" in found:
        prefs.pace = found["pace"]
        changed.append("pace")
    for key in ("home_city", "traveller_type", "travel_mode", "hotel_tier", "food_pref"):
        if key in found and getattr(prefs, key) != found[key]:
            setattr(prefs, key, found[key])
            changed.append(key)
    if "home_city" in found:
        prefs.start_answered = True
    if "travel_mode" in found:
        prefs.travel_mode_answered = True
    for key in CHOICE_KEYS:
        if key in found and getattr(prefs, key) != found[key]:
            setattr(prefs, key, found[key])
            changed.append(key)
    if "include_stay" in found and not prefs.budget_scope:
        prefs.budget_scope = "all"  # the stay question replaces the budget scope question
    return changed


def acknowledge(prefs: TripPreferences, changed: list[str], cat: Catalog) -> str:
    bits = []
    if "multi" in changed:
        legs = [
            cat.cities[c.city]["name"] + (f" ({c.days} {'day' if c.days == 1 else 'days'})" if c.days else "")
            for c in prefs.multi
        ]
        bits.append(", ".join(legs[:-1]) + " and " + legs[-1])
        total = prefs.days or prefs.multi_total
        if total:
            bits.append(f"{total} days in total")
    if "city" in changed and prefs.city in cat.cities:
        bits.append(cat.cities[prefs.city]["name"])
    if "days" in changed and prefs.days:
        capped = " (the most I can plan at once)" if "days_capped" in changed else ""
        bits.append(f"{prefs.days} {'day' if prefs.days == 1 else 'days'}{capped}")
    if "start_date" in changed and prefs.start_date:
        bits.append(f"from {prefs.start_date:%a %d %b %Y}")
    if "home_city" in changed and prefs.home_city in cat.cities:
        bits.append(f"travelling from {cat.cities[prefs.home_city]['name']}")
    if "traveller_type" in changed:
        bits.append("foreign visitor" if prefs.traveller_type == "foreign" else "Pakistani visitor")
    if "travel_mode" in changed:
        bits.append("by car" if prefs.travel_mode == "car" else "by bus")
    if ("group_size" in changed or "group_type" in changed) and (prefs.group_size or prefs.group_type):
        n = prefs.group_size
        if prefs.group_type == "solo" or not n:
            bits.append(prefs.group_type or "")
        else:
            bits.append(f"{n} {'person' if n == 1 else 'people'}")
    if "budget" in changed and prefs.budget:
        if prefs.budget_each and prefs.size() > 1:
            bits.append(f"{money(prefs.budget)} ({money(prefs.budget_each)} each)")
        elif prefs.budget_each:
            bits.append(f"{money(prefs.budget_each)} per person")
        else:
            bits.append(money(prefs.budget))
    if "interests" in changed and prefs.interests:
        bits.append(", ".join(cat.interests[i]["label"].lower() for i in prefs.interests if i in cat.interests))
    if "exclusions" in changed and prefs.exclusions:
        bits.append(
            "no " + ", ".join(cat.interests[i]["label"].lower() for i in prefs.exclusions if i in cat.interests)
        )
    if "preferred_places" in changed and prefs.city in cat.cities:
        names = [place["name"] for place in cat.pois(prefs.city) if place["id"] in prefs.preferred_places]
        if names:
            bits.append("prioritising " + ", ".join(names))
    if "excluded_places" in changed and prefs.excluded_places:
        bits.append(f"skipping {len(prefs.excluded_places)} {'place' if len(prefs.excluded_places) == 1 else 'places'}")
    if "pace" in changed:
        bits.append(f"{prefs.pace} pace")
    if "include_travel" in changed:
        bits.append("only inside the city" if prefs.include_travel is False else "trip there included")
    if "fuel_type" in changed:
        bits.append(prefs.fuel_type or "")
    if "include_fuel" in changed:
        bits.append("fuel not counted" if prefs.include_fuel is False else "fuel counted")
    if "include_stay" in changed:
        bits.append("hotels not counted" if prefs.include_stay is False else "hotels counted")
    if "include_food" in changed:
        bits.append("only places" if prefs.include_food is False else "food counted")
    return ("Got it: " + ", ".join(bits) + ". ") if bits else ""


# Details a message may carry besides the answer to the question just asked
SIDE_DETAILS = (
    "days",
    "group_size",
    "group_type",
    "budget",
    "budget_per_person",
    "start_date",
    "travel_mode",
    "pace",
    "needs",
    "traveller_type",
    "interests",
    "exclusions",
    "interests_answered",
    "hotel_tier",
    "food_pref",
)
# ... except the ones the question itself is about
ASKED_ABOUT = {
    "multi_days": ("days",),
    "travel_budget": ("budget", "budget_per_person", "travel_mode"),
    "long_drive": ("days",),
    "more_cities": ("days",),
    "stay": ("hotel_tier", "needs"),
    "hotel_tier": ("hotel_tier", "budget"),
    "include_food": ("interests", "exclusions", "interests_answered"),
    "budget_scope": ("budget",),
    "travel_mode": ("travel_mode",),
    "fuel_type": ("travel_mode",),
    "food_pref": ("interests", "exclusions", "interests_answered", "food_pref"),
}


def side_details(text: str, awaiting: str, cat: Catalog, today: dt.date, city: str | None) -> dict:
    t = normalise(text)
    if awaiting == "stay" and (details.NO_HOTEL.search(t) or details.RECOMMEND.search(t)):
        return {}
    found = extract_rules(text, cat, today, "", city)
    skip = ASKED_ABOUT.get(awaiting, ())
    out = {k: v for k, v in found.items() if k in SIDE_DETAILS and k not in skip}
    if len(text.split()) < 4:  # "food", "shopping" as short answers are not new interests
        for key in ("interests", "exclusions", "interests_answered"):
            out.pop(key, None)
    return out


def question_answer(text: str, prefs: TripPreferences, cat: Catalog) -> str:
    """A short answer from the catalogue to a question or greeting, or ""."""
    t = normalise(text).strip()
    if SMALL_TALK.search(t):
        return "You're welcome. " if re.search(r"\b(thanks|thank you|shukriya)\b", t) else "Hello! "
    if not (QUESTION.search(t) or t.endswith("?") or re.match(r"(can you )?(tell|show|suggest|recommend)\b", t)):
        return ""
    city = find_city(Text(t), cat) or prefs.city
    if re.search(r"\b(which|what) (cities|places can you plan)\b|\bwhere can (i|we) go\b", t):
        return "I can plan " + ", ".join(c["name"] for c in cat.cities.values()) + ". "
    if re.search(r"\b(places?|see|visit|do there|attractions?|famous)\b", t) and city in cat.cities and cat.pois(city):
        top = sorted(cat.pois(city), key=lambda p: -p["priority"])[:6]
        return f"In {cat.cities[city]['name']} you can see " + ", ".join(p["name"] for p in top) + ". "
    if re.search(r"\b(cost|price|expensive|how much|budget)\b", t) and city in cat.cities:
        c = cat.cities[city]
        return (
            f"In {c['name']}, a budget hotel room is about {money(c['hotel_budget'])} a night "
            f"and food about {money(c['meal_pp_day'])} per person a day. "
        )
    return ""


def bare_number(text: str, prefs: TripPreferences, q) -> tuple[str, list[str]] | None:
    """A lone number given to another question ("6" while asked where from): ask what it counts."""
    m = re.fullmatch(r"\s*(\d{1,2})\s*", text)
    if not m or int(m[1]) < 1:
        return None
    n = int(m[1])
    options = []
    if not prefs.group_size and n <= 30:
        options.append(f"{n} {'person' if n == 1 else 'people'}")
    if not prefs.days and n <= MAX_DAYS:
        options.append(f"{n} {'day' if n == 1 else 'days'}")
    if not options:
        return None
    return f"Is {n} the number of {' or '.join(o.split()[1] for o in options)}? " + q.text, [*options, *q.suggestions]


def handle_turn(
    prefs: TripPreferences,
    awaiting: str,
    cat: Catalog,
    today: dt.date,
    llm: LLM,
    text: str | None = None,
    patch: dict | None = None,
    geocode: details.Geocoder | None = None,
) -> Turn:
    prefs = prefs.model_copy(deep=True)
    was_ready = awaiting == "confirm"
    changed: list[str] = []
    found: dict = {}
    note = ""

    if patch:
        changed += apply_patch(prefs, patch)
    if text and text.strip() and awaiting in details.DETAIL_FIELDS and prefs.city in cat.cities:
        side = side_details(text, awaiting, cat, today, prefs.city)
        asked = question_answer(text, prefs, cat)
        # "we are 5 people now" or a question is not the name of a hotel
        if awaiting == "stay" and (side or asked):
            ok, note, again = False, "", ""
        else:
            ok, note, again = details.answer(awaiting, text, prefs, cat, geocode or osm.geocode)
        if ok:
            note = acknowledge(prefs, merge(prefs, side), cat) + note
            if again:
                q = ask(again, prefs, cat)
                return Turn(prefs, note + q.text, q.suggestions, q.field)
            q = next_question(prefs, cat, today)
            if q:
                return Turn(prefs, note + q.text, q.suggestions, q.field)
            reply = note + "Here is your trip: " + summary(prefs, cat) + " Shall I create your plans?"
            return Turn(prefs, reply, ["Create plans", "Change budget", "Change dates"], "confirm", True)
        if awaiting == "more_cities":
            other = {k for k in extract_rules(text, cat, today, "", prefs.city) if k != "city"}
            if other and not details.find_cities(text, cat):
                prefs.more_answered = True  # moved on to other details: one city it is
            else:
                # Keep an unrecognized city attached to this question. The general
                # preference extractor must not mark unrelated fields as answered.
                q = ask(awaiting, prefs, cat)
                return Turn(prefs, "I couldn't add that city yet. " + q.text, q.suggestions, q.field)
    too_few = ""
    if text and text.strip():
        found = extract(text, cat, today, llm, awaiting, prefs.city)
        if awaiting == "food_pref":
            for key in ("interests", "exclusions"):
                if found.get(key) == ["food"]:
                    found.pop(key)
            if not (found.get("interests") or found.get("exclusions")):
                found.pop("interests_answered", None)
        if FEWER_DAYS.search(text.lower()):
            found["change"] = "days"
        cities = details.find_cities(text, cat)
        if len(cities) >= 2:  # a multi-city trip
            found.pop("city", None)
            total = found.pop("days", None)
            *first, (last, last_days) = cities
            if last_days and last_days == total and not any(d for _, d in first):
                # "lahore islamabad murree 6 days": 6 is the whole trip, not Murree's share
                cities = [*first, (last, None)]
            details.set_multi(prefs, cities)
            prefs.multi_total = None
            if total and len(cities) <= total <= MAX_DAYS and prefs.multi_missing():
                prefs.multi_total = total
            elif total and total < len(cities):
                too_few = f"{total} {'day is' if total == 1 else 'days are'} too few for {len(cities)} cities: each needs at least one day. "
            changed.append("multi")
        changed += merge(prefs, found)

    if found.get("budget_error"):
        return Turn(prefs, found["budget_error"], [], "budget", False, "", found)

    # "change budget" -> ask about that field directly
    if found.get("change") and found["change"] not in changed:
        q = ask(found["change"], prefs, cat)
        return Turn(prefs, q.text, q.suggestions, q.field, False, "", found)

    q = next_question(prefs, cat, today)
    ack = acknowledge(prefs, changed, cat) + too_few
    if q and q.field == "city" and text and ASK_RECOMMEND.search(text.lower()):
        reply, sug = recommend(prefs, q.field, cat)
        return Turn(prefs, ack + reply, sug or q.suggestions, q.field, False, "", found)
    if q and text and (told := question_answer(text, prefs, cat)):
        return Turn(prefs, told + ack + q.text, q.suggestions, q.field, False, "", found)
    if q:
        if not changed and text and ASK_RECOMMEND.search(text.lower()):
            reply, sug = recommend(prefs, q.field, cat)
            return Turn(prefs, reply, sug or q.suggestions, q.field, False, "", found)
        if not changed and text:
            if awaiting == "food_pref" and q.field == "food_pref":
                return Turn(
                    prefs,
                    "I couldn’t identify a cuisine or type of food in that reply. What would you prefer?",
                    q.suggestions,
                    q.field,
                )
            if awaiting == "city" and not prefs.city:
                names = ", ".join(c["name"] for c in cat.cities.values())
                return Turn(
                    prefs,
                    f"For now I can plan trips to {names}. Which one would you like?",
                    q.suggestions,
                    q.field,
                    False,
                    "",
                    found,
                )
            if offer := bare_number(text, prefs, q):
                return Turn(prefs, offer[0], offer[1], q.field, False, "", found)
            return Turn(prefs, "Sorry, I did not catch that. " + q.text, q.suggestions, q.field, False, "", found)
        return Turn(prefs, ack + q.text, q.suggestions, q.field, False, "", found)

    # Everything needed is known
    if was_ready and found.get("affirm") and not changed:
        return Turn(prefs, "Creating your plans now.", [], "confirm", True, "generate", found)
    reply = ack + "Here is your trip: " + summary(prefs, cat) + " Shall I create your plans?"
    return Turn(prefs, reply, ["Create plans", "Change budget", "Change dates"], "confirm", True, "", found)
