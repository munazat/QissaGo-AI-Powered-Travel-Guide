"""All settings come from environment variables (or the .env file).

Copy `.env.example` to `.env` and change values there. Never commit `.env`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore")

    app_name: str = "QissaGo API"
    database_url: str = "postgresql+psycopg://qissago:qissago@localhost:5432/qissago"

    # Login tokens
    jwt_secret: str = "change-me-in-your-env-file-use-a-long-random-value"
    jwt_expire_hours: int = 72

    # Chatbot language model: "ollama" (free, runs on your laptop) or "none" (rules only)
    llm_provider: str = "ollama"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"
    # With a Gemini key (https://aistudio.google.com/apikey) it replaces the local model for
    # understanding messages. LLM_PROVIDER=none switches every model off.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_timeout_seconds: float = 20.0
    llm_timeout_seconds: float = 25.0
    llm_plan_overviews: bool = True
    # Writing a narration takes longer than reading a chat message.
    narration_timeout_seconds: float = 90.0

    # Live weather from Open-Meteo (free, no key). Set false to always use seasonal estimates.
    live_weather: bool = True

    # OpenStreetMap (free): hotels, food and addresses. Results are cached on disk.
    live_osm: bool = True
    osm_timeout_seconds: float = 8.0

    # Fuel for own-car trips. These are the only fuel prices the app uses.
    # To update: open the latest OGRA price notice (ogra.org.pk, "Notifications" > petroleum prices),
    # copy the petrol (MS) and high speed diesel (HSD) prices per litre, and set the date of that
    # notice as the "checked on" date, here or in .env (PETROL_PKR_PER_LITRE, PETROL_CHECKED_ON, ...).
    petrol_pkr_per_litre: float = 315.0
    petrol_checked_on: str = "2026-12-08"  # date of the notice; empty shows "price date not set"
    diesel_pkr_per_litre: float | None = 341.0  # if None, diesel trips use the petrol price and say so
    diesel_checked_on: str = "2026-12-08"  # date of the notice the diesel price comes from
    car_km_per_litre: float = 12.0  # typical small car on the highway

    # "dev" prints reset codes in the log when SMTP is not set; use "prod" on a server
    app_env: str = "dev"

    # Email (SMTP) for password reset codes. Gmail: smtp.gmail.com, 587, an app password.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    # Travel videos: FFmpeg from this path, else the system PATH, else the imageio-ffmpeg package.
    ffmpeg_path: str = ""
    video_dir: str = ""  # where finished videos are kept; empty = backend/media/videos
    video_keep_per_user: int = 5  # older videos of a user are deleted when a new one is made
    video_link_minutes: int = 30  # how long a download link works

    # Which websites may call the API (Flutter web dev server, GitHub Pages ...). "*" = any.
    cors_origins: str = "*"

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
