"""Shared cost rules used by the chatbot (budget checks) and the Budget agent.

All money is computed here in code, never by the LLM. City prices come from cities.csv
(each with a source URL); the national figures below are documented where they are defined.
"""

from __future__ import annotations

import math

from app.core.config import get_settings
from app.services import distances

KM_PER_DAY_FLOOR = 12  # minimum local travel assumed per day

# Intercity bus fare per km per person. Listed Islamabad-Bahawalpur fares (626 km) were Rs 3,100
# (executive) to Rs 4,050 (business), with Rs 3,380 typical, checked 2026-12-08.
# https://pkbuses.com/bus-services/faisal-movers/islamabad-rawalpindi-to-bahawalpur
BUS_PKR_PER_KM = 5.4

# Intercity taxi (car with driver) per car, per km of the road travelled one way, with a smallest
# booking. Listed one-way sedan fares Islamabad-Bahawalpur were Rs 19,000 to 37,000, checked 2026-12-08.
# https://kumrattourism.com/shop-2/islamabad-to-bahawalpur-rent-car-toyota-corolla-online-booking/
INTERCITY_TAXI_PKR_PER_KM = 50
INTERCITY_TAXI_MINIMUM = 5000

# Own car: fuel prices and km per litre live in one place, app/core/config.py (see the note there
# on updating them from the OGRA notice).
PETROL_PKR_PER_LITRE = get_settings().petrol_pkr_per_litre
CAR_KM_PER_LITRE = get_settings().car_km_per_litre
FUEL_TYPES = ("petrol", "diesel")
NO_PRICE_DATE = "price date not set"

JEEP_SEATS = 5  # people per hired jeep
TRAVEL_MODES = ("bus", "car", "taxi")
LUXURY_FACTOR = 2.5  # 4-5 star hotels compared with the city's mid-range rate (an estimate)


def cars(size: int) -> int:
    """Number of shared cars/taxis, allowing at most four travellers per vehicle."""
    return max(1, math.ceil(size / 4))


def jeeps(size: int) -> int:
    return max(1, math.ceil(size / JEEP_SEATS))


def rooms(size: int) -> int:
    return max(1, math.ceil(size / 2))


def nights(days: int) -> int:
    return max(days - 1, 0)


def meals(city: dict, days: int, size: int) -> int:
    return city["meal_pp_day"] * days * size


def hotel_rate(city: dict, tier: str = "budget") -> int:
    if tier == "luxury":
        return int(round(city["hotel_mid"] * LUXURY_FACTOR, -2))
    return city["hotel_mid"] if tier == "mid" else city["hotel_budget"]


def stay(city: dict, days: int, size: int, tier: str = "budget", no_stay: bool = False) -> int:
    if no_stay:
        return 0
    return hotel_rate(city, tier) * nights(days) * rooms(size)


def entry_pp(poi: dict, traveller_type: str = "local") -> int:
    """Per-person cost at a place: the foreign fee for foreign visitors when one is set."""
    if traveller_type == "foreign":
        return poi.get("cost_foreign") or poi["cost_pp"]
    return poi["cost_pp"]


def needs_jeep(poi: dict) -> bool:
    return poi.get("access") == "jeep"


def jeep_cost(city: dict, jeep_days: int, size: int) -> int:
    """Hired jeep with driver (fuel included) for each day that visits a jeep-only place."""
    return city.get("jeep_per_day", 0) * jeep_days * jeeps(size)


def fuel(fuel_type: str | None = "petrol") -> dict:
    """Price per litre for the fuel type, with the date it was checked (from the settings).
    Diesel uses the petrol price until a diesel price is set, and says so."""
    s = get_settings()
    diesel = fuel_type == "diesel"
    price = s.diesel_pkr_per_litre if diesel else s.petrol_pkr_per_litre
    note = ""
    if price is None:
        price, note = s.petrol_pkr_per_litre, "diesel price not set, petrol price used"
    checked = (s.diesel_checked_on if diesel and not note else s.petrol_checked_on) or ""
    return {
        "type": "diesel" if diesel else "petrol",
        "per_litre": price,
        "km_per_litre": s.car_km_per_litre,
        "checked_on": checked,
        "note": note,
    }


def car_pkr_per_km(fuel_type: str | None = "petrol") -> float:
    f = fuel(fuel_type)
    return f["per_litre"] / f["km_per_litre"]


def local_rate(city: dict, mode: str = "bus", fuel_type: str | None = "petrol", fuel_counted: bool = True) -> int:
    """Cost per km of getting around inside the city. Own car: only fuel (0 when fuel is left out).
    Otherwise the city's taxi or rickshaw rate."""
    if mode == "car":
        return round(car_pkr_per_km(fuel_type)) if fuel_counted else 0
    return city["transport_per_km"]


def road_trip_km(home_id: str | None, city_id: str) -> float | None:
    """There and back by road, or None without road data."""
    if not home_id or home_id == city_id:
        return None
    km = distances.road_km(home_id, city_id)
    return None if km is None else 2 * km


def travel_to_city(
    home_id: str | None,
    city_id: str,
    size: int,
    mode: str = "bus",
    fuel_type: str | None = "petrol",
) -> int:
    """Return trip by road from the home city: bus seats, fuel for own cars, or hired cars with driver."""
    if not home_id or home_id == city_id:
        return 0
    km = distances.road_km(home_id, city_id)
    if km is None:
        return 0
    if mode == "car":
        return int(round(2 * km * car_pkr_per_km(fuel_type) * cars(size), -2))
    if mode == "taxi":
        one_way = max(INTERCITY_TAXI_MINIMUM, km * INTERCITY_TAXI_PKR_PER_KM)
        return int(round(2 * one_way * cars(size), -2))
    return int(round(2 * km * BUS_PKR_PER_KM * size, -2))


def one_way_cost(start: str | None, end: str | None, size: int, mode: str, fuel: str | None) -> int:
    if not start or not end:
        return 0
    return int(round(travel_to_city(start, end, size, mode, fuel) / 2, -2))


def minimum_trip_cost(
    city: dict,
    days: int,
    size: int,
    no_stay: bool = False,
    home_id: str | None = None,
    mode: str = "bus",
    scope: str | None = "all",
    *,
    count_stay: bool = True,
    count_travel: bool = True,
    fuel_type: str | None = "petrol",
    count_food: bool = True,
) -> int:
    """Cheapest sensible trip, with the same cost lines as the plan total.
    With scope "places_food" (or count_stay / count_travel off) hotel or travel are left out."""
    if scope == "places_food":
        count_stay = count_travel = False
    rate = local_rate(city, mode, fuel_type, count_travel or mode != "car")
    transport = KM_PER_DAY_FLOOR * days * rate * cars(size)
    total = (meals(city, days, size) if count_food else 0) + transport
    if count_stay:
        total += stay(city, days, size, "budget", no_stay)
    if count_travel:
        total += travel_to_city(home_id, city.get("id", ""), size, mode, fuel_type)
    return total


def round_up(value: int, step: int = 5000) -> int:
    return int(math.ceil(value / step) * step)
