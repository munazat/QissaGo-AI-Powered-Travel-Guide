"""Trip details asked after the main questions, one at a time:
start city (checked against the device location), whether the trip there is in the plan,
where to stay, hotel type, whether hotels are in the cost, what the budget covers,
how to get around, fuel type and cost, a check on long drives, and food preference."""

from __future__ import annotations

import re
from collections.abc import Callable

from app.schemas.preferences import MAX_DAYS, CityDays, TripPreferences
from app.services import distances
from app.services.catalog import Catalog
from app.services.geo import haversine_km

from .extractor import NEGATION, Text, city_negated, find_city, normalise

# Asked in three groups: where the trip starts (right after the city), what the money covers
# (before the budget, because it changes the minimum), and food (at the end).
EARLY = ("start", "include_travel", "more_cities")
SWAP_DESTINATION = re.compile(
    r"\b(actually|instead|rather|make it|change (?:it|the city|city|destination|the destination)"
    r"|switch (?:it )?to|go to|going to|trip to|visit|let'?s do|nahi\b.*\bbalke|ki jagah)\b"
)
BEFORE_BUDGET = (
    "long_drive",
    "stay",
    "hotel_tier",
    "include_stay",
    "include_food",
    "budget_scope",
    "travel_mode",
    "fuel_type",
    "include_fuel",
)
LATE = ("food_pref",)
DETAIL_FIELDS = ("multi_days", "home_city", "travel_budget", *EARLY, *BEFORE_BUDGET, *LATE)
IN_CITY_KM = 40
LONG_DRIVE_HOURS = 6  # a one-day trip with more driving than this (both ways) gets a warning

YES = re.compile(r"^(yes|yeah|yep|yup|ya|haan|han|ji|correct|right|sure|ok|okay)\b")
NO = re.compile(r"^(no|nope|nah|nahi|not really)\b")
ONLY = re.compile(r"\b(only|just|single|one city|no more)\b")
ALREADY = re.compile(r"\b(already|i am in|i'm in|we are in|we're in|here|live in|living in|same city|local)\b")
OTHER = re.compile(r"\b(another|different|other) (city|place)\b|\bsomewhere else\b")
INSIDE = re.compile(r"\b(only|inside|within|just the city|already there|no travel|skip travel)\b")
ADD_DAY = re.compile(r"\b(add|another|extra|one more|more) (a )?days?\b|\b2 days\b|\btwo days\b")
CONTINUE = re.compile(r"\b(continue|anyway|keep it|fine|go ahead|that'?s ok|it'?s ok|no problem)\b")
BUS_TAXI = re.compile(r"\b(bus|coach|daewoo|taxi|cab)\b")
AMOUNT = re.compile(r"(\d[\d,]*)\s*(k|thousand|hazaar|hazar|lakh|lac)?\b")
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
    ("chinese", re.compile(r"\b(chinese|cantonese|sichuan|szechuan)\b")),
    ("cafe", re.compile(r"\b(cafe|coffee|bakery|tea)\b")),
    ("desi", re.compile(r"\b(desi|pakistani|local|traditional|bbq|barbecue|karahi|biryani|tikka|street food)\b")),
    (
        "anything",
        re.compile(
            r"\b(anything|any|no preferences?|whatever|doesn'?t matter|don'?t mind|all|none|no|nothing|everything)\b"
        ),
    ),
]


def food_preference(text: str) -> str | None:
    text = " ".join(normalise(text).split()).strip(" .!?")
    for food, pattern in FOODS:
        for match in pattern.finditer(text):
            if NEGATION.search(text[: match.start()]):
                continue
            if food == "anything" and match[0] in {"any", "no", "none", "all", "nothing"} and match[0] != text:
                continue
            if food == "anything" and re.search(r"\b(?:but|except|other than)\b", text[match.end() :]):
                continue
            return food
    if re.search(r"\b(?:no|not|avoid|without|skip|don'?t|never)\b", text):
        return None
    phrase = re.fullmatch(
        r"(?:(?:i|we)(?: (?:like|love|prefer|want|would (?:like|love|prefer))|'d (?:like|love|prefer))|can we have)\s+(.+)",
        text,
    )
    if phrase is None:
        phrase = re.fullmatch(r"(.+?)\s+(?:food|cuisine)(?: please)?", text)
    if phrase is None:
        return None
    query = re.sub(r"\s+(?:food|cuisine|please)$", "", phrase[1])
    query = re.sub(r"\s+(?:food|cuisine)$", "", query).strip()
    if query in {"food", "cuisine", "restaurants", "a restaurant", "something", "good food"}:
        return None
    if query.startswith(("to ", "my ", "our ")):
        return None
    return query if len(query) <= 30 and re.fullmatch(r"[a-z]+(?:[ -][a-z]+)*", query) else None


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
                if re.search(r"\b(from|leaving)\s*$", t[max(0, m.start() - 10) : m.start()]) or city_negated(t, m):
                    continue  # the home city or one ruled out, not a destination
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


def fill_last_city(prefs: TripPreferences, cat: Catalog | None = None) -> str:
    """With the total known, the last city without days gets what is left."""
    open_legs = [c for c in prefs.multi if c.days is None]
    if not prefs.multi_total or len(open_legs) != 1:
        return ""
    left = prefs.multi_total - sum(c.days or 0 for c in prefs.multi)
    if left < 1:
        return ""
    open_legs[0].days = left
    said = f"{_name(cat, open_legs[0].city)} gets the other {left} {'day' if left == 1 else 'days'}. " if cat else ""
    return total_days(prefs) or said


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


def road_trip(prefs: TripPreferences) -> bool:
    """There is a road trip from a known home city to the destination."""
    if not prefs.home_city or prefs.home_city == prefs.city or prefs.multi:
        return False
    return bool(distances.road_km(prefs.home_city, prefs.city or ""))


def drive_hours(prefs: TripPreferences) -> float:
    """Hours of driving one way, or 0 when the trip there is not in the plan."""
    if prefs.include_travel is False or not road_trip(prefs):
        return 0.0
    return distances.road_hours(prefs.home_city, prefs.city) or 0.0


def long_drive(prefs: TripPreferences) -> bool:
    """A one-day trip with more than LONG_DRIVE_HOURS of driving both ways."""
    return prefs.days == 1 and 2 * drive_hours(prefs) > LONG_DRIVE_HOURS


def _fuel_matters(prefs: TripPreferences) -> bool:
    """Fuel questions only for an own-car road trip whose travel is in the total."""
    return (
        prefs.travel_mode == "car"
        and road_trip(prefs)
        and prefs.include_travel is not False
        and prefs.budget_scope != "places_food"
    )


def _name(cat: Catalog, cid: str | None) -> str:
    return cat.cities[cid]["name"] if cid in cat.cities else str(cid or "").title()


def nearest_cities(cat: Catalog, lat: float, lon: float, skip: set[str] = frozenset()) -> list[dict]:
    """Cities ordered by distance from a point."""
    rest = [c for cid, c in cat.cities.items() if cid not in skip]
    return sorted(rest, key=lambda c: haversine_km(lat, lon, c["lat"], c["lon"]))


def detail(field: str, prefs: TripPreferences, cat: Catalog) -> tuple[str, str, list[str]] | None:
    """The question for one detail, or None when it is answered or not needed."""
    dest = cat.cities[prefs.city]["name"]
    if field == "start" and not prefs.start_answered:
        cur = prefs.current_city
        if cur == prefs.city:  # already in the trip city: nothing to ask
            prefs.start_answered, prefs.home_city = True, None
            return None
        if cur in cat.cities:
            name = cat.cities[cur]["name"]
            return (
                "start",
                f"Your location shows you are in {name}. Are you travelling from {name} to {dest}?",
                ["Yes", f"I am already in {dest}", "From another city"],
            )
        others = [c["name"] for cid, c in cat.cities.items() if cid != prefs.city][:3]
        return "start", "Where are you starting from?", [f"Already in {dest}", *others]
    if field == "include_travel" and prefs.include_travel is None and road_trip(prefs):
        home = _name(cat, prefs.home_city)
        return (
            "include_travel",
            f"Should the plan include the trip from {home} to {dest}, or only places inside {dest}?",
            ["Include the trip", f"Only inside {dest}"],
        )
    if field == "long_drive" and not prefs.trip_ok and long_drive(prefs):
        home, h = _name(cat, prefs.home_city), drive_hours(prefs)
        return (
            "long_drive",
            f"The drive from {home} to {dest} is about {h:.1f} hours each way, "
            f"so a one-day trip has about {2 * h:.0f} hours on the road. What would you like to do?",
            ["Add a day", f"Only inside {dest}", "Continue anyway"],
        )
    if field == "more_cities" and not prefs.more_answered and not prefs.multi:
        c = cat.cities[prefs.city]
        near = nearest_cities(cat, c["lat"], c["lon"], {prefs.city, prefs.home_city or ""})[:2]
        return "more_cities", f"Only {dest}, or more cities too?", [f"Only {dest}", *(f"Add {n['name']}" for n in near)]
    if field == "stay" and needs_hotel(prefs) and not prefs.stay_answered:
        return "stay", "Where will you stay? Hotel name, area or address.", ["Recommend for me", "No hotel needed"]
    if field == "hotel_tier" and needs_hotel(prefs) and not prefs.hotel_tier:
        return "hotel_tier", "Which kind of hotel?", ["Budget", "Mid-range", "Luxury"]
    if field == "include_stay" and needs_hotel(prefs) and prefs.include_stay is None:
        return "include_stay", "Do you want hotels and night stays included in the cost?", ["Yes", "No"]
    if field == "include_food" and prefs.include_food is None:
        return (
            "include_food",
            "Should food be in the plan and its cost, or only places?",
            ["Include food", "Only places"],
        )
    if field == "budget_scope" and not prefs.budget_scope and prefs.include_stay is None:
        return (
            "budget_scope",
            "Does your budget cover hotel, food and travel, or only places and food?",
            ["Everything", "Places and food only"],
        )
    if field == "travel_mode" and not prefs.travel_mode_answered:
        return "travel_mode", "How will you get around?", ["Own car", "Public transport", "Taxi"]
    if field == "fuel_type" and _fuel_matters(prefs) and not prefs.fuel_type:
        return "fuel_type", "Does your car use petrol or diesel?", ["Petrol", "Diesel"]
    if field == "include_fuel" and _fuel_matters(prefs):
        if prefs.include_fuel is None:
            home = _name(cat, prefs.home_city)
            return (
                "include_fuel",
                f"You are travelling from {home} to {dest}. Should I include the fuel cost?",
                ["Yes", "No"],
            )
    if field == "food_pref" and prefs.include_food is not False and not prefs.food_pref:
        return "food_pref", "Any food preference?", ["Desi", "Fast food", "Vegetarian", "Anything"]
    return None


def next_detail(
    prefs: TripPreferences, cat: Catalog, fields: tuple[str, ...] = (*EARLY, *BEFORE_BUDGET, *LATE)
) -> tuple[str, str, list[str]] | None:
    """The next detail to ask from `fields`: (field, question, suggestions), or None when all are answered."""
    for f in fields:
        q = detail(f, prefs, cat)
        if q:
            return q
    return None


def _first(rules: list[tuple[str, re.Pattern]], text: str) -> str | None:
    return next((value for value, rx in rules if rx.search(text)), None)


def _set_home(prefs: TripPreferences, city_id: str | None) -> None:
    prefs.home_city = None if city_id == prefs.city else city_id
    prefs.start_answered = True


def _amount(t: str) -> int | None:
    m = AMOUNT.search(t.replace("rs", " "))
    if not m:
        return None
    n = int(m.group(1).replace(",", ""))
    units = {"k": 1000, "thousand": 1000, "hazar": 1000, "hazaar": 1000, "lakh": 100000, "lac": 100000}
    n *= units.get(m.group(2) or "", 1)
    return n if n >= 1000 else None


def _travel_budget(t: str, prefs: TripPreferences) -> tuple[bool, str, str]:
    """Answer to "the trip there does not fit your budget": a higher budget, bus or taxi,
    leaving out the fuel, or only places inside the city."""
    if INSIDE.search(t):
        prefs.include_travel = False
        return True, "", ""
    if re.search(r"\b(leave out|without|no|skip) (the )?fuel\b", t):
        prefs.include_fuel = False
        return True, "", ""
    m = BUS_TAXI.search(t)
    if m:
        prefs.travel_mode = "taxi" if m.group(1) in ("taxi", "cab") else "bus"
        prefs.travel_mode_answered = True
        return True, "", ""
    n = _amount(t)
    if n:
        prefs.budget = n
        return True, "", ""
    return False, "", ""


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
        leg = next(c for c in prefs.multi if c.city == city)
        leg.days = n
        if prefs.multi_total:
            given = sum(c.days or 0 for c in prefs.multi)
            open_legs = [c for c in prefs.multi if c.days is None]
            if given + len(open_legs) > prefs.multi_total:
                leg.days = None
                left = prefs.multi_total - given + n - len(open_legs)
                name = cat.cities[city]["name"]
                return (
                    True,
                    f"The trip is {prefs.multi_total} days in total, so {name} can have at most {left}. ",
                    "multi_days",
                )
            return True, fill_last_city(prefs, cat) or total_days(prefs), ""
        return True, total_days(prefs), ""

    if field in ("start", "home_city"):
        if SWAP_DESTINATION.search(t):
            return False, "", ""  # "actually make it Karachi" changes where they go, not where from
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

    if field == "include_travel":
        if INSIDE.search(t) or NO.search(t):
            prefs.include_travel = False
            return True, "", ""
        if YES.search(t) or re.search(r"\b(include|with|trip|travel)\b", t):
            prefs.include_travel = True
            return True, "", ""
        return False, "", ""

    if field == "long_drive":
        if ADD_DAY.search(t):
            prefs.days = 2
            return True, "", ""
        if INSIDE.search(t):
            prefs.include_travel = False
            return True, "", ""
        if CONTINUE.search(t) or YES.search(t):
            prefs.trip_ok = True
            return True, "", ""
        return False, "", ""

    if field == "travel_budget":
        return _travel_budget(t, prefs)

    if field == "include_stay":
        if YES.search(t) or re.search(r"\b(include|with|everything|all)\b", t):
            prefs.include_stay, prefs.budget_scope = True, prefs.budget_scope or "all"
            return True, "", ""
        if NO.search(t) or re.search(r"\b(without|exclude|leave)\b", t):
            prefs.include_stay, prefs.budget_scope = False, prefs.budget_scope or "all"
            return True, "", ""
        return False, "", ""

    if field == "include_food":
        negative = re.search(r"\b(no|not|without|exclude|skip|don'?t|dont)\b", t)
        if re.search(r"\bfood\b|\bmeals\b", t) and not negative:
            prefs.include_food = True  # "Include food", "Places and food only"
            return True, "", ""
        if negative or re.search(r"\b(only|just)\b", t) or NO.search(t):
            prefs.include_food = False
            return True, "", ""
        if YES.search(t) or re.search(r"\b(include|everything|all|anything)\b", t):
            prefs.include_food = True
            return True, "", ""
        return False, "", ""

    if field == "fuel_type":
        m = re.search(r"\b(petrol|diesel|gas|gasoline)\b", t)
        if m:
            prefs.fuel_type = "diesel" if m.group(1) == "diesel" else "petrol"
        elif RECOMMEND.search(t):
            prefs.fuel_type = "petrol"
        return bool(prefs.fuel_type), "", ""

    if field == "include_fuel":
        if YES.search(t) or re.search(r"\b(include|with)\b", t):
            prefs.include_fuel = True
            return True, "", ""
        if NO.search(t) or re.search(r"\b(without|exclude|leave)\b", t):
            prefs.include_fuel = False
            return True, "", ""
        return False, "", ""

    if field == "more_cities":
        added = [(c, d) for c, d in find_cities(text, cat) if c != prefs.city]
        if added:
            set_multi(prefs, [(prefs.city, prefs.days), *added])
            prefs.more_answered = True
            return True, total_days(prefs), ""
        if ONLY.search(t) or NO.search(t):
            prefs.more_answered = True
            return True, "", ""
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
        food = food_preference(t)
        if food:
            prefs.food_pref = food
        return bool(food), "", ""
    return False, "", ""
