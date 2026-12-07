"""Request and response shapes for the API."""

from __future__ import annotations

import datetime as dt
import re

from pydantic import BaseModel, EmailStr, Field, field_validator

from .preferences import PreferencesPatch, TripPreferences


# ----------------------------------------------------------------------------- auth
def check_password(v: str) -> str:
    """8+ characters with an uppercase, a lowercase, a number and a special character."""
    if len(v) < 8:
        raise ValueError("Password must be at least 8 characters")
    if not re.search(r"[A-Z]", v):
        raise ValueError("Password needs an uppercase letter")
    if not re.search(r"[a-z]", v):
        raise ValueError("Password needs a lowercase letter")
    if not re.search(r"\d", v):
        raise ValueError("Password needs a number")
    if not re.search(r"[^A-Za-z0-9]", v):
        raise ValueError("Password needs a special character")
    return v


class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(max_length=128)

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        return check_password(v)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class ForgotIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")
    new_password: str = Field(max_length=128)

    @field_validator("new_password")
    @classmethod
    def strong(cls, v: str) -> str:
        return check_password(v)


class MessageOut(BaseModel):
    detail: str


class UserOut(BaseModel):
    id: int
    name: str
    email: str


class AuthOut(BaseModel):
    token: str
    user: UserOut


# ----------------------------------------------------------------------------- chat
class ChatIn(BaseModel):
    """Send `text` (typed message) and/or `patch` (button taps)."""

    text: str | None = Field(default=None, max_length=1000)
    patch: PreferencesPatch | None = None


class ChatMessageOut(BaseModel):
    role: str
    content: str
    created_at: dt.datetime


class ChatTurnOut(BaseModel):
    session_id: str
    reply: str
    suggestions: list[str]  # quick-reply chips
    awaiting: str  # field the bot is asking about ("" if none)
    missing: list[str]
    ready: bool  # true when plans can be generated
    action: str = ""  # "generate" when the user just confirmed
    preferences: TripPreferences
    new_chat: bool = False  # the message started a new chat (session_id is the new one)


class ChatSessionOut(ChatTurnOut):
    messages: list[ChatMessageOut]
    plans: list[ItineraryOut] = []  # the latest plans made from this chat


class ChatHistoryItem(BaseModel):
    """One of the last chats in the history drawer."""

    session_id: str
    city_id: str | None
    city_name: str
    start_date: dt.date | None
    status: str
    created_at: dt.datetime


# ----------------------------------------------------------------------------- itineraries
class GenerateIn(BaseModel):
    """Either a chat session id, or full preferences from the quick-select form."""

    session_id: str | None = None
    preferences: TripPreferences | None = None


class ItinerarySummary(BaseModel):
    id: str
    batch_id: str
    city_id: str
    city_name: str
    variant: str
    title: str
    label: str
    match_score: int
    total_cost: int
    start_date: dt.date
    days: int
    saved: bool
    image: str
    created_at: dt.datetime


class ItineraryOut(ItinerarySummary):
    preferences: dict
    plan: dict


class GenerateOut(BaseModel):
    batch_id: str
    itineraries: list[ItineraryOut]
    trace: list[dict]
    weather_source: str


class ChatStartIn(BaseModel):
    """Optional device location sent when a chat starts."""

    current_lat: float | None = Field(None, ge=-90, le=90)
    current_lon: float | None = Field(None, ge=-180, le=180)


ChatSessionOut.model_rebuild()
