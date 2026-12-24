"""Trip preferences: the one object filled by the chatbot AND by the quick-select buttons."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

GroupType = Literal["solo", "couple", "family", "friends"]
Pace = Literal["relaxed", "balanced", "packed"]
Need = Literal["kids", "elderly", "indoor", "late_start", "no_stay"]
TravellerType = Literal["local", "foreign"]
TravelMode = Literal["bus", "car", "taxi"]  # bus = public transport
HotelTier = Literal["budget", "mid", "luxury"]
BudgetScope = Literal["all", "places_food"]  # what the budget has to pay for
FuelType = Literal["petrol", "diesel"]

DEFAULT_GROUP_SIZE = {"solo": 1, "couple": 2, "family": 4, "friends": 4}
MAX_DAYS = 7

# Required before plans can be made, in the order the chatbot asks for them.
REQUIRED_FIELDS = ["city", "days", "start_date", "group_type", "budget"]


class CityDays(BaseModel):
    """One city of a multi-city trip."""

    city: str
    days: int | None = Field(default=None, ge=1, le=MAX_DAYS)


class TripPreferences(BaseModel):
    """Everything is optional while chatting; the clarification handler asks for what's missing."""

    city: str | None = None
    start_date: dt.date | None = None
    days: int | None = Field(default=None, ge=1, le=MAX_DAYS)
    budget: int | None = Field(default=None, ge=0)  # total PKR for the whole group
    group_type: GroupType | None = None
    group_size: int | None = Field(default=None, ge=1, le=30)
    interests: list[str] = []
    interests_answered: bool = False  # true once the user picked interests or said "anything"
    exclusions: list[str] = []  # interest ids the user does not want
    excluded_places: list[str] = []  # place ids the user does not want
    preferred_places: list[str] = []  # catalogue places the user mentioned by name
    pace: Pace = "balanced"
    needs: list[Need] = []
    traveller_type: TravellerType = "local"  # foreign visitors pay foreign entry fees
    home_city: str | None = None  # optional: add the road trip from this city
    end_city: str | None = None  # optional separate end point
    travel_mode: TravelMode = "bus"
    # Asked after the main details, one question at a time
    current_city: str | None = None  # from the device location
    current_lat: float | None = None
    current_lon: float | None = None
    start_answered: bool = False
    stay_name: str | None = None
    stay_lat: float | None = None
    stay_lon: float | None = None
    stay_answered: bool = False
    hotel_tier: HotelTier | None = None
    budget_scope: BudgetScope | None = None
    travel_mode_answered: bool = False
    more_answered: bool = False  # asked whether the trip covers more cities
    food_pref: str | None = None  # desi, fast food, vegetarian, chinese, cafe, anything
    multi: list[CityDays] = []  # two or more cities, in travel order; city = the first one
    multi_total: int | None = Field(default=None, ge=2, le=MAX_DAYS)  # total days said before the split
    budget_each: int | None = Field(default=None, ge=0)  # said "per person"; the total follows the group
    # What the plan and its cost include. None = not asked yet (counted as included).
    include_travel: bool | None = None  # False = plan only inside the city: no road trip, no travel cost
    fuel_type: FuelType | None = None  # own car
    include_fuel: bool | None = None  # False = fuel left out of the total
    include_stay: bool | None = None  # False = hotels and night stays left out of the total
    include_food: bool | None = None  # False = only places: food left out of the total, no restaurants named
    trip_ok: bool = False  # the user chose to continue with a long drive on a short trip

    def multi_missing(self) -> str | None:
        """The first city of a multi-city trip whose number of days is still unknown."""
        return next((c.city for c in self.multi if c.days is None), None)

    def missing(self) -> list[str]:
        out = []
        for f in REQUIRED_FIELDS:
            if f == "budget" and self.group_type in ("family", "friends") and not self.group_size:
                out.append("group_size")  # ask "how many people" before the budget
            if getattr(self, f) is None:
                out.append(f)
        return out

    def size(self) -> int:
        if self.group_size:
            return self.group_size
        return DEFAULT_GROUP_SIZE.get(self.group_type or "", 1)


class PreferencesPatch(BaseModel):
    """What a button tap sends: only the fields that changed."""

    city: str | None = None
    start_date: dt.date | None = None
    days: int | None = Field(default=None, ge=1, le=MAX_DAYS)
    budget: int | None = Field(default=None, ge=0)
    group_type: GroupType | None = None
    group_size: int | None = Field(default=None, ge=1, le=30)
    interests: list[str] | None = None
    exclusions: list[str] | None = None
    pace: Pace | None = None
    needs: list[Need] | None = None
    traveller_type: TravellerType | None = None
    home_city: str | None = None
    travel_mode: TravelMode | None = None
    current_city: str | None = None
    current_lat: float | None = Field(default=None, ge=-90, le=90)
    current_lon: float | None = Field(default=None, ge=-180, le=180)
    hotel_tier: HotelTier | None = None
    budget_scope: BudgetScope | None = None
    food_pref: str | None = Field(default=None, max_length=30)
    include_travel: bool | None = None
    fuel_type: FuelType | None = None
    include_fuel: bool | None = None
    include_stay: bool | None = None
    include_food: bool | None = None
