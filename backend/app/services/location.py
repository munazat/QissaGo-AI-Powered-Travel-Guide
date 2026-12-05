"""Where is the user? GPS point or typed place -> nearest supported city."""

from __future__ import annotations

from app.agents.intake.extractor import Text, find_city
from app.services import osm
from app.services.catalog import Catalog
from app.services.geo import haversine_km

IN_CITY_KM = 40  # closer than this to a city centre counts as being in that city
NEAR_CITY_KM = 250  # further than this from every city: outside the area we cover


def nearest_city(cat: Catalog, lat: float, lon: float) -> tuple[dict, float]:
    city = min(cat.cities.values(), key=lambda c: haversine_km(lat, lon, c["lat"], c["lon"]))
    return city, round(haversine_km(lat, lon, city["lat"], city["lon"]), 1)


def describe(cat: Catalog, lat: float, lon: float, name: str = "") -> dict:
    city, km = nearest_city(cat, lat, lon)
    known = km <= NEAR_CITY_KM
    return {
        "name": name,
        "lat": lat,
        "lon": lon,
        "city_id": city["id"] if known else None,
        "city_name": city["name"] if known else None,
        "km_from_city": km,
        "in_city": km <= IN_CITY_KM,
    }


def resolve_text(cat: Catalog, text: str) -> dict | None:
    """City name (typos allowed) first, then any address or hotel name through Nominatim."""
    cid = find_city(Text(text.lower()), cat)
    if cid:
        c = cat.cities[cid]
        return describe(cat, c["lat"], c["lon"], c["name"])
    hit = osm.geocode(text)
    return describe(cat, hit["lat"], hit["lon"], hit["name"]) if hit else None
