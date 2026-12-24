"""Database tables (PostgreSQL).

Places data (cities, interests, places) is loaded from CSV files by `scripts/seed_db.py`.
Everything else (users, chats, itineraries, agent runs) is written by the app.
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .session import Base


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _uuid() -> str:
    return uuid.uuid4().hex


# ----------------------------------------------------------------------------- places
poi_interests = Table(
    "poi_interests",
    Base.metadata,
    Column("poi_id", ForeignKey("pois.id", ondelete="CASCADE"), primary_key=True),
    Column("interest_id", ForeignKey("interests.id", ondelete="CASCADE"), primary_key=True),
)


class City(Base):
    __tablename__ = "cities"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # e.g. "lahore"
    name: Mapped[str] = mapped_column(String(80))
    province: Mapped[str] = mapped_column(String(80), default="")
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    aliases: Mapped[str] = mapped_column(String(200), default="")  # "lhr|lahor"
    hotel_budget: Mapped[int] = mapped_column(Integer)  # PKR per room per night
    hotel_mid: Mapped[int] = mapped_column(Integer)
    meal_pp_day: Mapped[int] = mapped_column(Integer)  # PKR per person per day
    transport_per_km: Mapped[int] = mapped_column(Integer)  # PKR per car per km
    jeep_per_day: Mapped[int] = mapped_column(Integer, default=0)  # PKR per hired jeep with driver, 0 = not needed
    speed_kmh: Mapped[float] = mapped_column(Float, default=24.0)  # typical local driving speed
    road_factor: Mapped[float] = mapped_column(Float, default=1.35)  # road km per straight-line km
    wiki_title: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str] = mapped_column(String(300), default="")  # path under /static
    image_credit: Mapped[str] = mapped_column(String(300), default="")

    pois: Mapped[list[Poi]] = relationship(back_populates="city")


class Interest(Base):
    __tablename__ = "interests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # e.g. "history"
    label: Mapped[str] = mapped_column(String(80))
    keywords: Mapped[str] = mapped_column(String(400), default="")  # words the chatbot recognises


class Poi(Base):
    """A place a traveller can visit."""

    __tablename__ = "pois"

    id: Mapped[str] = mapped_column(String(60), primary_key=True)  # e.g. "lhr_fort"
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(40))
    cost_pp: Mapped[int] = mapped_column(Integer, default=0)  # PKR per person for locals, entry + typical extras
    cost_foreign: Mapped[int] = mapped_column(Integer, default=0)  # PKR per person for foreign visitors
    access: Mapped[str] = mapped_column(String(20), default="")  # "jeep" when only reachable by hired jeep
    visit_minutes: Mapped[int] = mapped_column(Integer, default=60)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    outdoor: Mapped[bool] = mapped_column(Boolean, default=True)
    best_time: Mapped[str] = mapped_column(String(10), default="any")  # morning|midday|evening|any
    open_time: Mapped[str] = mapped_column(String(5), default="09:00")
    close_time: Mapped[str] = mapped_column(String(5), default="21:00")
    priority: Mapped[int] = mapped_column(Integer, default=2)  # 3 = must-see, 1 = optional
    wiki_title: Mapped[str] = mapped_column(String(200), default="")
    wiki_url: Mapped[str] = mapped_column(String(300), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str] = mapped_column(String(300), default="")
    image_credit: Mapped[str] = mapped_column(String(300), default="")
    image_license: Mapped[str] = mapped_column(String(120), default="")
    checked_on: Mapped[str] = mapped_column(String(10), default="")  # date the entry fee was checked

    city: Mapped[City] = relationship(back_populates="pois")
    interests: Mapped[list[Interest]] = relationship(secondary=poi_interests)


# ----------------------------------------------------------------------------- users
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PasswordReset(Base):
    """One-time reset code. Only a hash of the code is stored."""

    __tablename__ = "password_resets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ----------------------------------------------------------------------------- chat
class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="collecting")  # collecting|ready|planned
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)
    awaiting: Mapped[str] = mapped_column(String(40), default="")  # field the bot just asked about
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)

    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="session", order_by="ChatMessage.id", cascade="all, delete-orphan"
    )


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # user | bot
    content: Mapped[str] = mapped_column(Text)
    extracted: Mapped[dict] = mapped_column(JSON, default=dict)  # what the extractor found
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)

    session: Mapped[ChatSession] = relationship(back_populates="messages")


# ----------------------------------------------------------------------------- itineraries
class Itinerary(Base):
    __tablename__ = "itineraries"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    batch_id: Mapped[str] = mapped_column(String(32), index=True)  # the 3 options made together
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"))
    variant: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(120))
    match_score: Mapped[int] = mapped_column(Integer)
    total_cost: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[dt.date] = mapped_column()
    days: Mapped[int] = mapped_column(Integer)
    preferences: Mapped[dict] = mapped_column(JSON)
    plan: Mapped[dict] = mapped_column(JSON)  # days, stops, totals, stats
    saved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentRun(Base):
    """One row per agent per plan generation: evidence of the multi-agent pipeline."""

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(32), index=True)
    agent: Mapped[str] = mapped_column(String(60))
    message: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ItineraryVersion(Base):
    __tablename__ = "itinerary_versions"
    __table_args__ = (UniqueConstraint("itinerary_id", "version", name="uq_itinerary_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    itinerary_id: Mapped[str] = mapped_column(ForeignKey("itineraries.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    plan: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ReplanRequest(Base):
    __tablename__ = "replan_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    itinerary_id: Mapped[str] = mapped_column(ForeignKey("itineraries.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    request_text: Mapped[str] = mapped_column(Text)
    parsed_change: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ----------------------------------------------------------------------------- narration
class Narration(Base):
    """Cached narration for one place in one persona (report §5.7.10, FR-8.5).

    Only narrations written by the language model are cached; when the model was not
    available the app reads the source text and tries the model again next time.
    `source_hash` detects a changed source, which makes the cached narration stale.
    """

    __tablename__ = "narrations"
    __table_args__ = (UniqueConstraint("poi_id", "persona_id", name="uq_narration_poi_persona"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    poi_id: Mapped[str] = mapped_column(ForeignKey("pois.id", ondelete="CASCADE"), index=True)
    persona_id: Mapped[str] = mapped_column(String(40))
    source_hash: Mapped[str] = mapped_column(String(64))
    sentences: Mapped[list] = mapped_column(JSON)
    generated_by: Mapped[str] = mapped_column(String(80))  # model name, e.g. "qwen2.5:3b"
    dropped: Mapped[list] = mapped_column(JSON, default=list)  # sentences removed by the grounding check
    audio_path: Mapped[str | None] = mapped_column(String(300), nullable=True)  # server audio, not used yet
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AudioAsset(Base):
    """One generated narration audio file: a script version read by one voice (§5.7.10).

    Rows are created when audio is requested ("pending") and filled in by the offline generator
    (scripts/generate_audio.py), which is the only place speech is synthesised. Playback only
    ever reads "ready" rows, so audio is never generated during playback, and a voice whose
    audio does not exist yet is reported as such instead of pretending.
    `target` is "<place>/<chapter>" for narration and "preview" for a voice's sample.
    """

    __tablename__ = "audio_assets"
    __table_args__ = (UniqueConstraint("target", "script_version", "voice_id", name="uq_audio_target_version_voice"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target: Mapped[str] = mapped_column(String(160), index=True)
    script_version: Mapped[int] = mapped_column(Integer, default=1)
    text_hash: Mapped[str] = mapped_column(String(64), default="")  # the exact script text that was read
    voice_id: Mapped[str] = mapped_column(String(40), index=True)
    provider: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | generating | ready | failed
    path: Mapped[str] = mapped_column(String(300), default="")  # under /static, e.g. /static/audio/...
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    segments: Mapped[list] = mapped_column(JSON, default=list)  # [{start_ms, end_ms}] per sentence
    error: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class StopQuestion(Base):
    """A traveller's question about a stop and the answer given (FR-Q1, UC-17).

    Kept so the traveller sees what they asked before, and so answers can be reviewed:
    `status` is "answered" or "not_available"; `evidence` holds the source sentences used.
    """

    __tablename__ = "stop_questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    poi_id: Mapped[str] = mapped_column(ForeignKey("pois.id", ondelete="CASCADE"), index=True)
    question: Mapped[str] = mapped_column(String(300))
    answer: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    generated_by: Mapped[str] = mapped_column(String(80), default="source-text")
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)


class VideoJob(Base):
    """One travel video of a plan (FR-V1, FR-V2, UC-18, UC-19).

    `status` goes queued -> rendering -> done, or failed with `error` said in plain words.
    The template is one of data/video/templates.json; the finished file is `output_path`.
    """

    __tablename__ = "video_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    itinerary_id: Mapped[str] = mapped_column(ForeignKey("itineraries.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    template_id: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    output_path: Mapped[str] = mapped_column(String(300), default="")
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    captions: Mapped[list[VideoCaption]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="VideoCaption.start_sec"
    )


class VideoCaption(Base):
    """The caption shown for one stop of a video, and when."""

    __tablename__ = "video_captions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_job_id: Mapped[str] = mapped_column(ForeignKey("video_jobs.id", ondelete="CASCADE"), index=True)
    poi_id: Mapped[str | None] = mapped_column(String(60), nullable=True)
    caption_text: Mapped[str] = mapped_column(String(400))
    start_sec: Mapped[float] = mapped_column(Float)
    end_sec: Mapped[float] = mapped_column(Float)

    job: Mapped[VideoJob] = relationship(back_populates="captions")
