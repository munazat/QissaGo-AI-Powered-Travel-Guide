"""Travel video requests and answers (FR-V1, FR-V2)."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field


class VideoTemplateOut(BaseModel):
    id: str
    name: str
    description: str
    orientation: str  # "portrait" or "landscape"
    seconds_per_stop: float
    max_stops: int
    estimated_seconds: float | None = None  # for the plan asked about


class VideoStart(BaseModel):
    template_id: str = Field(min_length=1, max_length=40)


class VideoCaptionOut(BaseModel):
    poi_id: str | None
    text: str
    start_sec: float
    end_sec: float


class VideoJobOut(BaseModel):
    id: str
    itinerary_id: str
    template_id: str
    template_name: str
    status: str  # queued | rendering | done | failed | expired
    progress: float
    error: str = ""
    duration_sec: float = 0
    size_bytes: int = 0
    created_at: dt.datetime
    finished_at: dt.datetime | None = None
    download_url: str | None = None  # a link that works without the login header, for a while
    captions: list[VideoCaptionOut] = []
