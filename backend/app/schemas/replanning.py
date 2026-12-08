from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.replanning.contracts import ChangeRequest, ReplanChoice, ReplanDiff, RouteLocation


class ReplanBody(BaseModel):
    request_text: str = Field(min_length=1, max_length=1000)
    change: ChangeRequest | None = None
    changes: list[ChangeRequest] | None = Field(default=None, min_length=1, max_length=10)
    preview: bool = False
    preview_token: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ProgressBody(BaseModel):
    day: int = Field(ge=1, le=31)
    completed_stop_ids: list[str] = Field(default_factory=list)
    skipped_stop_ids: list[str] = Field(default_factory=list)
    current_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    current_lat: float | None = Field(default=None, ge=-90, le=90)
    current_lon: float | None = Field(default=None, ge=-180, le=180)
    reroute: bool = False


class ReplanResponse(BaseModel):
    itinerary_id: str
    version: int
    plan: dict
    diff: ReplanDiff
    trace: list[dict]
    resolved_changes: list[ChangeRequest] = Field(default_factory=list)
    preview_token: str | None = None


class ReplanChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=1000)


class LighterDay(BaseModel):
    day: int | None = Field(default=None, ge=1, le=31)


class ReplanChatBody(BaseModel):
    request_text: str = Field(min_length=1, max_length=1000)
    messages: list[ReplanChatMessage] = Field(default_factory=list, max_length=6)
    selected_day: int | None = Field(default=None, ge=1, le=31)
    location: RouteLocation | None = None
    lighter_day: LighterDay | None = None
    draft: list[ChangeRequest] = Field(default_factory=list, max_length=10)


class ReplanChatResponse(BaseModel):
    share_location_day: int | None = None
    message: str | None = None
    choices: list[ReplanChoice] = Field(default_factory=list)
    lighter_day: LighterDay | None = None
    preview: ReplanResponse | None = None


class VersionResponse(BaseModel):
    id: int
    version: int
    plan: dict
    reason: str | None
    created_at: datetime


class RestoreBody(BaseModel):
    version: int = Field(ge=1)


class WeatherSuggestionResponse(BaseModel):
    suggestions: list[dict]
