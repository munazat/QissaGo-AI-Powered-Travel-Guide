from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field, model_validator


class ChangeKind(StrEnum):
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


class ChangeRequest(BaseModel):
    kind: ChangeKind
    place_id: str | None = None
    day: int | None = Field(default=None, ge=1, le=31)
    target_day: int | None = Field(default=None, ge=1, le=31)
    days_to_keep: int | None = Field(default=None, ge=1, le=31)
    minutes: int = Field(default=60, ge=15, le=240)
    start_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    budget_amount: int | None = Field(default=None, ge=0)
    context: dict[str, str | int | float | bool] = Field(default_factory=dict)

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
