from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ChangeKind(StrEnum):
    TRIP_SETTINGS = "trip_settings"
    DAY_ENDPOINT = "day_endpoint"
    ROUTE_LOCATION = "route_location"
    VISIT_DURATION = "visit_duration"
    ADD = "add"
    REMOVE = "remove"
    CLEAR_STOPS = "clear_stops"
    SHORTEN_TRIP = "shorten_trip"
    MARK_VISITED = "mark_visited"
    MARK_SKIPPED = "mark_skipped"
    UPDATE_BUDGET = "update_budget"
    UPDATE_CONTEXT = "update_context"
    MOVE = "move"
    START_LATER = "start_later"
    CHANGE_DAY = "change_day"
    UPDATE_COSTS = "update_costs"  # what the total includes: fuel, travel to the city, hotels
    POSTPONE = "postpone"  # move the upcoming days to other dates
    SWAP_DAYS = "swap_days"
    REPLACE = "replace"  # another place instead of a stop, or a fresh set for a day
    EXCLUDE = "exclude"  # no more places of one kind
    STAY = "stay"  # where the traveller sleeps


class RouteLocation(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class TripSettings(BaseModel):
    days: int | None = Field(default=None, ge=1, le=7)
    days_delta: int | None = Field(default=None, ge=-7, le=7)
    group_size: int | None = Field(default=None, ge=1, le=30)
    group_delta: int | None = Field(default=None, ge=-30, le=30)
    budget: int | None = Field(default=None, ge=0, le=100_000_000)
    budget_delta: int | None = Field(default=None, ge=-100_000_000, le=100_000_000)
    destination: str | None = None
    append_city: str | None = None
    remove_city: str | None = None
    departure_city: str | None = None
    arrival_city: str | None = None
    city_days: int = Field(default=1, ge=1, le=7)
    food_pref: str | None = Field(default=None, max_length=30)
    interests: list[str] | None = Field(default=None, max_length=20)
    include_food: bool | None = None
    travel_mode: Literal["bus", "car", "taxi"] | None = None
    hotel_tier: Literal["budget", "mid", "luxury"] | None = None
    no_stay: bool | None = None
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    needs: list[Literal["kids", "elderly", "indoor", "late_start"]] | None = None

    @model_validator(mode="after")
    def validate_settings(self) -> TripSettings:
        pairs = ((self.days, self.days_delta), (self.group_size, self.group_delta), (self.budget, self.budget_delta))
        if any(a is not None and b is not None for a, b in pairs):
            raise ValueError("Specify either a new value or the amount to change it by.")
        if sum(bool(value) for value in (self.destination, self.append_city, self.remove_city)) > 1:
            raise ValueError("Specify each city change separately.")
        if not any(value is not None for key, value in self.model_dump().items() if key != "city_days"):
            raise ValueError("Specify which trip setting should change.")
        return self


class ChangeRequest(BaseModel):
    kind: ChangeKind
    place_id: str | None = None
    trip: TripSettings | None = None
    endpoint: Literal["start", "end"] | None = None
    location: RouteLocation | None = None
    earlier: bool = False
    visit_minutes: int | None = Field(default=None, ge=15, le=360)
    day: int | None = Field(default=None, ge=1, le=31)
    target_day: int | None = Field(default=None, ge=1, le=31)
    days_to_keep: int | None = Field(default=None, ge=1, le=31)
    minutes: int = Field(default=60, ge=15, le=240)
    start_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    budget_amount: int | None = Field(default=None, ge=0)
    context: dict[str, str | int | float | bool] = Field(default_factory=dict)
    shift_days: int | None = Field(default=None, ge=-60, le=60)
    new_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    query: str | None = Field(default=None, max_length=60)
    name: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def validate_fields(self) -> ChangeRequest:
        if (
            self.kind
            in (
                ChangeKind.ADD,
                ChangeKind.MARK_VISITED,
                ChangeKind.MARK_SKIPPED,
                ChangeKind.MOVE,
                ChangeKind.CHANGE_DAY,
            )
            and not self.place_id
        ):
            raise ValueError("place_id is required for this change")
        if self.kind == ChangeKind.ROUTE_LOCATION and not (self.location and self.day):
            raise ValueError("Both a day and valid coordinates are required.")
        if self.kind == ChangeKind.VISIT_DURATION and not (self.place_id and self.visit_minutes):
            raise ValueError("Specify a stop and its new visit duration.")
        if self.kind == ChangeKind.TRIP_SETTINGS and self.trip is None:
            raise ValueError("Specify the trip settings to update.")
        if self.kind == ChangeKind.DAY_ENDPOINT and not (self.endpoint and self.place_id):
            raise ValueError("Specify a starting or finishing place for the day.")
        if self.kind == ChangeKind.REMOVE and not (self.place_id or self.day):
            raise ValueError("Which stop or day are you referring to?")
        if self.kind == ChangeKind.CLEAR_STOPS and self.day is None:
            raise ValueError("Which day should I clear?")
        if self.kind in (ChangeKind.ADD, ChangeKind.CHANGE_DAY) and not self.day:
            raise ValueError("day is required for this change")
        if self.kind in (ChangeKind.MOVE, ChangeKind.CHANGE_DAY) and not self.target_day:
            raise ValueError("target_day is required for this change")
        if self.kind == ChangeKind.UPDATE_BUDGET and self.budget_amount is None:
            raise ValueError("budget_amount is required for this change")
        if self.kind in (ChangeKind.UPDATE_CONTEXT, ChangeKind.UPDATE_COSTS) and not self.context:
            raise ValueError("context is required for this change")
        if self.kind == ChangeKind.POSTPONE and self.shift_days is None and not self.new_date:
            raise ValueError("Say by how many days, or to which date, the trip should move.")
        if self.kind == ChangeKind.SWAP_DAYS and not (self.day and self.target_day):
            raise ValueError("Which two days should be swapped?")
        if self.kind == ChangeKind.REPLACE and not (self.place_id or self.day):
            raise ValueError("Which stop or day should change?")
        if self.kind == ChangeKind.EXCLUDE and not self.query:
            raise ValueError("Which kind of place should be left out?")
        if self.kind == ChangeKind.STAY and not (self.location and self.name):
            raise ValueError("Where will you stay?")
        return self


class ChangeSet(BaseModel):
    changes: list[ChangeRequest] = Field(min_length=1, max_length=10)


class ReplanChoice(ChangeSet):
    label: str


class StopLookupError(ValueError):
    """The requested stop could not be located."""


class ReplanClarification(ValueError):
    def __init__(self, message: str, choices: list[ReplanChoice]):
        super().__init__(message)
        self.choices = choices


class ReplanIn(BaseModel):
    request_text: str = Field(min_length=1, max_length=1000)
    change: ChangeRequest | None = None


class ReplanDiff(BaseModel):
    affected_days: list[int]
    cleared_days: list[int] = Field(default_factory=list)
    removed_days: list[int] = Field(default_factory=list)
    added_days: list[int] = Field(default_factory=list)
    trip_budget: int | None = None
    settings: list[str] = Field(default_factory=list)
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    visited: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    cost_before: int | None = None
    cost_after: int | None = None
    moved: list[str] = Field(default_factory=list)
    budget_amount: int | None = None
    context: dict[str, str | int | float | bool] = Field(default_factory=dict)
    reason: str
    message: str = ""  # plain words for the traveller, e.g. "Your stops stay the same."
    allow_over_budget: bool = False  # a stated fact (more people, a better hotel): warn, do not refuse


class ReplanOut(BaseModel):
    itinerary_id: str
    version: int
    plan: dict
    diff: ReplanDiff
    trace: list[dict]


class VersionSummary(BaseModel):
    id: int
    version: int
    reason: str | None
    created_at: object


class WeatherSuggestion(BaseModel):
    day: int
    stop_id: str
    stop_name: str
    message: str
    suggested_place_id: str | None = None
    suggested_place_name: str | None = None
