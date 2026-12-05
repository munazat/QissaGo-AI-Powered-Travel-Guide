"""Narrator voices and the text-to-speech providers behind them.

Voices are data (data/narration/voices.json); provider voice ids appear nowhere else. A provider
is anything with `synthesize(text, voice) -> (samples, sample_rate)`; Kokoro is the one in use.
Swapping or adding a provider means adding a class here and an entry in voices.json.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.core.config import BACKEND_DIR

NARRATION_DATA = BACKEND_DIR / "data" / "narration"
VOICES_FILE = NARRATION_DATA / "voices.json"
PRONUNCIATIONS_FILE = NARRATION_DATA / "pronunciations.json"


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    provider: str
    provider_voice: str
    language: str
    gender: str
    accent: str
    grade: str
    characteristics: tuple[str, ...]
    style: str
    speed: float
    reviewed: bool
    offered: bool = True  # shown in the app (every story is recorded in it)

    def public(self) -> dict:
        """What the app may see: everything except the provider's own voice id."""
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "language": self.language,
            "gender": self.gender,
            "accent": self.accent,
            "grade": self.grade,
            "characteristics": list(self.characteristics),
            "style": self.style,
            "reviewed": self.reviewed,
        }


@dataclass(frozen=True)
class VoiceCatalog:
    voices: dict[str, Voice]
    default_voice: str
    providers: dict[str, dict]
    preview_text: str


def parse_voices(data: dict) -> VoiceCatalog:
    voices = {}
    for v in data["voices"]:
        voices[v["id"]] = Voice(
            id=v["id"],
            name=v["name"],
            provider=v["provider"],
            provider_voice=v["provider_voice"],
            language=v.get("language", "en-US"),
            gender=v["gender"],
            accent=v.get("accent", ""),
            grade=v.get("grade", ""),
            characteristics=tuple(v.get("characteristics", ())),
            style=v.get("style", ""),
            speed=float(v.get("speed", 1.0)),
            reviewed=bool(v.get("reviewed", False)),
            offered=bool(v.get("offered", True)),
        )
    default = data.get("default_voice") or next(iter(voices))
    if default not in voices or not voices[default].offered:
        raise ValueError(f"default_voice {default} must be an offered voice in voices.json")
    return VoiceCatalog(voices, default, data.get("providers", {}), data.get("preview_text", ""))


def offered(catalog: VoiceCatalog) -> list[Voice]:
    """The narrators the app offers."""
    return [v for v in catalog.voices.values() if v.offered]


@lru_cache(maxsize=1)
def load_voices(path: Path = VOICES_FILE) -> VoiceCatalog:
    return parse_voices(json.loads(path.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def load_pronunciations(path: Path = PRONUNCIATIONS_FILE) -> dict[str, str]:
    if not path.exists():
        return {}
    words = json.loads(path.read_text(encoding="utf-8")).get("words", {})
    return {w: d["phonemes"] for w, d in words.items()}


def spoken_text(text: str) -> str:
    """Text as it should be read aloud: symbols spelled out so the voice does not stumble."""
    text = re.sub(r"\s*°\s*C\b", " degrees Celsius", text)
    text = re.sub(r"(\d)\s*km\b", r"\1 kilometres", text)
    text = re.sub(r"(\d)\s*ft\b", r"\1 feet", text)
    text = re.sub(r"(\d)\s*m\b", r"\1 metres", text)
    text = re.sub(r"(\d+)(st|nd|rd|th)[- ]century", r"\1\2 century", text)
    text = re.sub(r"\bc\.\s*(\d)", r"around \1", text)
    text = text.replace("&", "and").replace('"', "").replace("“", "").replace("”", "")
    return re.sub(r"\s+", " ", text).strip()


class SpeechProvider(Protocol):
    name: str

    def synthesize(self, text: str, voice: Voice) -> tuple[list[float], int]: ...


class KokoroProvider:
    """Kokoro-82M, run locally. Needs the optional TTS environment (requirements-tts.txt)."""

    name = "kokoro"

    def __init__(self, pronunciations: dict[str, str] | None = None):
        self._pipelines: dict[str, object] = {}
        self.pronunciations = load_pronunciations() if pronunciations is None else pronunciations

    def _pipeline(self, language: str):
        from kokoro import KPipeline  # imported here so the API never needs PyTorch

        code = "b" if language == "en-GB" else "a"
        if code not in self._pipelines:
            self._pipelines[code] = KPipeline(lang_code=code)  # weights from hexgrad/Kokoro-82M, cached
        return self._pipelines[code]

    def with_pronunciations(self, text: str) -> str:
        for word, phonemes in self.pronunciations.items():
            text = re.sub(rf"(?<![\w\[]){re.escape(word)}(?![\w\]])", f"[{word}](/{phonemes}/)", text)
        return text

    def synthesize(self, text: str, voice: Voice) -> tuple[list[float], int]:
        import numpy as np

        pipe = self._pipeline(voice.language)
        chunks = []
        for _, _, audio in pipe(self.with_pronunciations(text), voice=voice.provider_voice, speed=voice.speed):
            if audio is not None:
                chunks.append(audio.numpy() if hasattr(audio, "numpy") else np.asarray(audio))
        return (np.concatenate(chunks) if chunks else np.zeros(0, dtype="float32")), 24000


PROVIDERS = {"kokoro": KokoroProvider}


def provider_for(voice: Voice) -> SpeechProvider:
    if voice.provider not in PROVIDERS:
        raise ValueError(f"No speech provider named {voice.provider}")
    return PROVIDERS[voice.provider]()
