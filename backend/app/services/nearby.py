"""Hotels and food places near a point, from OpenStreetMap, with estimated prices.

No free API gives real prices, so each price is estimated from the city's sourced rates
(cities.csv) and the place's type or star rating, and is marked estimated=True.
"""

from __future__ import annotations

from app.agents import costs
from app.services import osm
from app.services.geo import haversine_km, osm_link

TIERS = ("budget", "mid", "luxury")
MEAL_FACTOR = {"fast_food": 0.8, "food_court": 0.8, "cafe": 0.9, "restaurant": 1.2}
FOOD_PREFS = {
    "desi": ("pakistani", "regional", "indian", "barbecue", "bbq", "kebab", "biryani", "karahi", "tikka", "haleem"),
    "fast food": ("burger", "pizza", "fried_chicken", "sandwich", "fast_food"),
    "vegetarian": ("vegetarian", "vegan"),
    "chinese": ("chinese", "cantonese", "sichuan", "szechuan"),
    "cafe": ("coffee_shop", "cafe", "tea", "bakery"),
}
GENERIC = {"hotel", "restaurant", "cafe", "guest house", "hostel", "motel", "fast food", "dhaba"}  # not real names
HOTEL_TYPES = "hotel|guest_house|hostel|motel"
FOOD_TYPES = "restaurant|fast_food|cafe|food_court"
# Each city's hotels and food places are fetched once from Nominatim (quick and reliable here)
# and kept for a week; plans then take the nearest ones from this list.
CITY_RADIUS_M = 15_000
POOL_TERMS = {
    HOTEL_TYPES: ["hotel", "guest house", "hostel"],
    FOOD_TYPES: ["restaurant", "fast food", "cafe", "bbq", "karahi", "biryani"],
}


def _place(el: dict) -> dict | None:
    """Overpass element or Nominatim row -> plain dict."""
    tags = el.get("tags") or el.get("extratags") or {}
    name = tags.get("name:en") or tags.get("name") or el.get("name")
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    if not name or name.strip().lower() in GENERIC or lat is None or lon is None:
        return None
    kind = tags.get("tourism") or tags.get("amenity") or el.get("type") or ""
    name = " ".join(name.split())
    if name == name.lower():  # map entries typed all in small letters: "atiq room" -> "Atiq Room"
        name = " ".join(w[:1].upper() + w[1:] for w in name.split())
    return {
        "name": name,
        "kind": kind,
        "lat": float(lat),
        "lon": float(lon),
        "stars": tags.get("stars", ""),
        "cuisine": tags.get("cuisine", ""),
        "vegetarian": tags.get("diet:vegetarian", "") in ("yes", "only"),
        "address": tags.get("addr:street", ""),
        "website": tags.get("website", ""),
    }


def city_pool(kinds: str, city: dict) -> list[dict]:
    """Every hotel (or food place) Nominatim lists around the city centre. Cached for a week."""

    def fetch() -> list[dict]:
        view = osm.box(city["lat"], city["lon"], CITY_RADIUS_M)
        rows = []
        for term in POOL_TERMS[kinds]:
            rows += osm.nominatim({"q": term, "limit": 50, "viewbox": view, "bounded": 1})
        return rows

    return osm.cached(f"pool|{kinds}|{city['id']}", fetch)


def _nearest(raw: list[dict], lat: float, lon: float) -> list[dict]:
    """Raw rows -> named places, nearest to (lat, lon) first, without repeated names."""
    seen, out = set(), []
    for el in raw:
        p = _place(el)
        if p and p["name"].lower() not in seen:
            seen.add(p["name"].lower())
            p["km"] = round(haversine_km(lat, lon, p["lat"], p["lon"]), 1)
            p["map"] = osm_link(p["lat"], p["lon"])
            out.append(p)
    return sorted(out, key=lambda p: p["km"])


def _search(
    kinds: str, terms: list[str], lat: float, lon: float, radius_m: int, limit: int, city: dict | None = None
) -> list[dict]:
    """Places within radius_m: from the city list when it has some, else a search around the point."""
    pool = []
    if city and {"id", "lat", "lon"} <= city.keys():
        try:
            wanted = set(kinds.split("|"))
            pool = [p for p in _nearest(city_pool(kinds, city), lat, lon) if p["kind"] in wanted]
        except osm.OsmUnavailable:
            pool = []
    close = [p for p in pool if p["km"] <= radius_m / 1000]
    if close:
        return close
    wider = [p for p in pool if p["km"] <= 3 * radius_m / 1000]  # a little further away
    try:
        return _around(kinds, terms, lat, lon, radius_m, limit) or wider
    except osm.OsmUnavailable:
        if wider:
            return wider
        raise


def _around(kinds: str, terms: list[str], lat: float, lon: float, radius_m: int, limit: int) -> list[dict]:
    key_tag = "tourism" if "hotel" in kinds else "amenity"
    query = f'[out:json][timeout:20];nwr["{key_tag}"~"^({kinds})$"](around:{radius_m},{lat:.4f},{lon:.4f});out center tags {limit};'

    def fetch() -> list[dict]:
        try:
            return osm.overpass(query)
        except Exception:
            rows = []
            for term in terms:  # backup source
                rows += osm.nominatim({"q": term, "limit": 20, "viewbox": osm.box(lat, lon, radius_m), "bounded": 1})
            return rows

    return _nearest(osm.cached(f"{kinds}|{lat:.3f}|{lon:.3f}|{radius_m}", fetch), lat, lon)


def warm(cities: list[dict]) -> None:
    """Fills the city lists ahead of time (run in the background at start-up)."""
    for c in cities:
        for kinds in (HOTEL_TYPES, FOOD_TYPES):
            try:
                city_pool(kinds, c)
            except osm.OsmUnavailable:
                pass


def hotel_tier(p: dict) -> str:
    stars = int(p["stars"][:1]) if p["stars"][:1].isdigit() else 0
    if stars >= 4:
        return "luxury"
    if stars == 3 or (p["kind"] == "hotel" and not stars):
        return "mid"
    return "budget"


def hotels(
    city: dict, lat: float, lon: float, tier: str | None = None, radius_m: int = 3000, limit: int = 8
) -> list[dict]:
    """Hotels and guest houses nearest first. tier=None keeps every tier."""
    found = _search(HOTEL_TYPES, ["hotel", "guest house"], lat, lon, radius_m, 60, city)
    out = []
    for p in found:
        p["tier"] = hotel_tier(p)
        if tier and p["tier"] != tier:
            continue
        p["price_per_night"] = costs.hotel_rate(city, p["tier"])
        p["estimated"] = True
        out.append(p)
    return out[:limit]


def meal_price(city: dict, kind: str) -> int:
    per_meal = city["meal_pp_day"] / 3 * MEAL_FACTOR.get(kind, 1.0)
    return int(round(per_meal / 50) * 50) or 50


def matches(p: dict, pref: str | None) -> bool:
    if not pref or pref == "anything":
        return True
    if pref == "vegetarian" and p.get("vegetarian"):
        return True
    words = FOOD_PREFS.get(pref, (pref,))
    text = " ".join(p.get(key) or "" for key in ("cuisine", "kind", "name")).lower()
    return any(w in text for w in words)


def food(
    city: dict, lat: float, lon: float, pref: str | None = None, radius_m: int = 1500, limit: int = 5
) -> list[dict]:
    """Food places nearest first, matching the food preference when any match."""
    found = _search(FOOD_TYPES, ["restaurant", "fast food"], lat, lon, radius_m, 80, city)
    liked = [p for p in found if matches(p, pref)] or found
    for p in liked:
        p["meal_pp"] = meal_price(city, p["kind"])
        p["estimated"] = True
    return liked[:limit]
