"""Trip details asked after the main questions, one at a time:
start city (checked against the device location), where to stay, hotel type,
what the budget covers, how to get around, and food preference."""

from __future__ import annotations

import re
from collections.abc import Callable

from app.schemas.preferences import MAX_DAYS, CityDays, TripPreferences
from app.services.catalog import Catalog
from app.services.geo import haversine_km

from .extractor import Text, find_city, normalise

DETAIL_FIELDS = ("multi_days", "start", "home_city", "stay", "hotel_tier", "budget_scope", "travel_mode", "food_pref")
IN_CITY_KM = 40

YES = re.compile(r"^(yes|yeah|yep|yup|ya|haan|han|ji|correct|right|sure|ok|okay)\b")
NO = re.compile(r"^(no|nope|nah|nahi|not really)\b")
ALREADY = re.compile(r"\b(already|i am in|i'm in|we are in|we're in|here|live in|living in|same city|local)\b")
OTHER = re.compile(r"\b(another|different|other) (city|place)\b|\bsomewhere else\b")
RECOMMEND = re.compile(r"\b(recommend|suggest|you choose|you pick|anything|any hotel|not sure|don't know|dont know)\b")
NO_HOTEL = re.compile(
    r"\b(no hotel|no need|don't need|dont need|not needed|relatives?|friends?'? (house|home|place)|"
    r"my (own )?(house|home)|our (own )?(house|home)|day trip)\b"
)
TIERS = [
    ("luxury", re.compile(r"\b(luxury|luxurious|5 star|five star|4 star|four star|premium|best|expensive)\b")),
    ("mid", re.compile(r"\b(mid|middle|medium|mid-range|midrange|average|standard|normal|3 star|three star)\b")),
    ("budget", re.compile(r"\b(budget|cheap|cheapest|economy|low|basic|hostel|guest ?house|affordable)\b")),
]
SCOPES = [
    ("places_food", re.compile(r"\b(only|just|places and food|food and places|without hotel|excluding|not hotel)\b")),
    ("all", re.compile(r"\b(everything|all|whole|hotels?|travel|including|yes)\b")),
]
MODES = [
    ("taxi", re.compile(r"\b(taxi|cab|careem|uber|indrive|in drive|yango|rickshaw|ride)\b")),
    ("car", re.compile(r"\b(car|drive|driving|own|self)\b")),
    ("bus", re.compile(r"\b(public|bus|metro|train|daewoo|coach|transport|wagon)\b")),
]
FOODS = [
    ("vegetarian", re.compile(r"\b(veg|vegetarian|vegan|no meat)\b")),
    ("fast food", re.compile(r"\b(fast ?food|burgers?|pizza|fries)\b")),
    ("chinese", re.compile(r"\b(chinese|asian)\b")),
    ("cafe", re.compile(r"\b(cafe|coffee|bakery|tea)\b")),
    ("desi", re.compile(r"\b(desi|pakistani|local|traditional|bbq|barbecue|karahi|biryani|tikka|street food)\b")),
    ("anything", re.compile(r"\b(anything|any|no preference|whatever|all|none|no|nothing|everything)\b")),
]
Geocoder = Callable[[str], dict | None]
WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def _number(t: str) -> int | None:
    m = re.search(r"\b(\d+)\b", t)
    if m:
        return int(m.group(1))
    return next((n for w, n in WORD_NUMBERS.items() if re.search(rf"\b{w}\b", t)), None)


def find_cities(text: str, cat: Catalog) -> list[tuple[str, int | None]]:
    """Every destination named in the message, in order, with its days when given:
    "3 days in Lahore and 2 in Islamabad" -> [("lahore", 3), ("islamabad", 2)]."""
    t = normalise(text)
    hits: dict[str, tuple[int, int | None]] = {}
    for cid, c in cat.cities.items():
        for name in {c["name"].lower(), *(a.lower() for a in c["aliases"])}:
            for m in re.finditer(rf"\b{re.escape(name)}\b", t):
                if re.search(r"\bfrom\s*$", t[max(0, m.start() - 8) : m.start()]):
                    continue  # the home city, not a destination
                before = re.search(r"(\d+)\s*(?:days?|nights?)?\s*(?:in|at)\s*$", t[max(0, m.start() - 20) : m.start()])
                after = re.match(r"\s*(?:for\s*)?(\d+)\s*(?:days?|nights?)", t[m.end() :])
                days = int((before or after).group(1)) if (before or after) else None
                if cid not in hits or m.start() < hits[cid][0]:
                    hits[cid] = (m.start(), days)
    return [(cid, d) for cid, (_, d) in sorted(hits.items(), key=lambda x: x[1][0])]


def set_multi(prefs: TripPreferences, cities: list[tuple[str, int | None]]) -> None:
    prefs.multi = [CityDays(city=c, days=d if d and 1 <= d <= MAX_DAYS else None) for c, d in cities]
    prefs.city = prefs.multi[0].city
    prefs.stay_answered = True  # hotels are suggested in each city
    total_days(prefs)


def total_days(prefs: TripPreferences) -> str:
    """Sets prefs.days once every city has days. Returns a note when the trip is too long."""
    if prefs.multi_missing():
        prefs.days = None
        return ""
    total = sum(c.days for c in prefs.multi)
    if total > MAX_DAYS:
        for c in prefs.multi:
            c.days = None
        prefs.days = None
        return f"The longest trip I can plan is {MAX_DAYS} days in total. "
    prefs.days = total
    return ""


def needs_hotel(prefs: TripPreferences) -> bool:
    return (prefs.days or 1) >= 2 and "no_stay" not in prefs.needs


def next_detail(prefs: TripPreferences, cat: Catalog) -> tuple[str, str, list[str]] | None:
    """The next detail to ask: (field, question, suggestions), or None when all are answered."""
    dest = cat.cities[prefs.city]["name"]
    if not prefs.start_answered:
        cur = prefs.current_city
        if cur == prefs.city:  # already in the trip city: nothing to ask
            prefs.start_answered, prefs.home_city = True, None
        elif cur in cat.cities:
            name = cat.cities[cur]["name"]
            return (
                "start",
                f"Your location shows you are in {name}. Are you travelling from {name} to {dest}?",
                ["Yes", f"I am already in {dest}", "From another city"],
            )
        else:
            others = [c["name"] for cid, c in cat.cities.items() if cid != prefs.city][:3]
            return "start", "Where are you starting from?", [f"Already in {dest}", *others]
    if needs_hotel(prefs) and not prefs.stay_answered:
        return "stay", "Where will you stay? Hotel name, area or address.", ["Recommend for me", "No hotel needed"]
    if needs_hotel(prefs) and not prefs.hotel_tier:
        return "hotel_tier", "Which kind of hotel?", ["Budget", "Mid-range", "Luxury"]
    if not prefs.budget_scope:
        return (
            "budget_scope",
            "Does your budget cover hotel, food and travel, or only places and food?",
            ["Everything", "Places and food only"],
        )
    if not prefs.travel_mode_answered:
        return "travel_mode", "How will you get around?", ["Own car", "Public transport", "Taxi"]
    if not prefs.food_pref:
        return "food_pref", "Any food preference?", ["Desi", "Fast food", "Vegetarian", "Anything"]
    return None


def _first(rules: list[tuple[str, re.Pattern]], text: str) -> str | None:
    return next((value for value, rx in rules if rx.search(text)), None)


def _set_home(prefs: TripPreferences, city_id: str | None) -> None:
    prefs.home_city = None if city_id == prefs.city else city_id
    prefs.start_answered = True


def answer(field: str, text: str, prefs: TripPreferences, cat: Catalog, geocode: Geocoder) -> tuple[bool, str, str]:
    """Applies an answer to a detail question.
    Returns (understood, note for the reply, field to ask next if it must be this one again or a follow-up)."""
    t = " ".join(text.lower().split())
    if not t:
        return False, "", ""

    if field == "multi_days":
        n = _number(t)
        city = prefs.multi_missing()
        if not n or not city or not 1 <= n <= MAX_DAYS:
            return False, "", ""
        next(c for c in prefs.multi if c.city == city).days = n
        return True, total_days(prefs), ""

    if field in ("start", "home_city"):
        city = find_city(Text(t), cat)
        if field == "start" and YES.search(t) and prefs.current_city:
            _set_home(prefs, prefs.current_city)
            return True, "", ""
        if city:
            _set_home(prefs, city)
            return True, "", ""
        if ALREADY.search(t):
            _set_home(prefs, None)
            return True, "", ""
        if OTHER.search(t) or (field == "start" and NO.search(t)):
            return True, "", "home_city"
        if field == "home_city" and len(t) >= 3:
            # a town without road data: plan from the destination only
            _set_home(prefs, None)
            return True, "I do not have road data for that city, so travel to the city is not counted. ", ""
        return False, "", ""

    if field == "stay":
        if NO_HOTEL.search(t):
            prefs.needs = sorted(set(prefs.needs) | {"no_stay"})
            prefs.stay_answered = True
            return True, "", ""
        if RECOMMEND.search(t):
            prefs.stay_answered = True
            return True, "", ""
        city = cat.cities[prefs.city]
        try:
            hit = geocode(f"{text.strip()}, {city['name']}")
        except Exception:  # map search offline: keep the name, plan from the city centre
            prefs.stay_name, prefs.stay_answered = text.strip()[:80], True
            return True, "Map search is not available, so days start from the city centre. ", ""
        if not hit or haversine_km(hit["lat"], hit["lon"], city["lat"], city["lon"]) > IN_CITY_KM:
            return True, f"I could not find that in {city['name']}. Try the area name. ", "stay"
        prefs.stay_name = text.strip()[:80]
        prefs.stay_lat, prefs.stay_lon = hit["lat"], hit["lon"]
        prefs.stay_answered = True
        return True, "", ""

    if field == "hotel_tier":
        tier = _first(TIERS, t) or ("mid" if RECOMMEND.search(t) else None)
        if tier:
            prefs.hotel_tier = tier
        return bool(tier), "", ""

    if field == "budget_scope":
        scope = _first(SCOPES, t)
        if scope:
            prefs.budget_scope = scope
        return bool(scope), "", ""

    if field == "travel_mode":
        mode = _first(MODES, t)
        if mode:
            prefs.travel_mode, prefs.travel_mode_answered = mode, True
        return bool(mode), "", ""

    if field == "food_pref":
        food = _first(FOODS, t)
        if food:
            prefs.food_pref = food
        return bool(food), "", ""
    return False, "", ""
