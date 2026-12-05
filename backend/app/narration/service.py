"""Loads or writes the narration for a stop, with caching (FR-8.5, NFR-P5)."""

from __future__ import annotations

import hashlib
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Narration, Poi
from app.services.llm import LLM

from .agent import narrate
from .personas import Persona


def source_hash(description: str) -> str:
    return hashlib.sha256((description or "").strip().encode()).hexdigest()


def stop_narration(
    db: Session, poi: Poi, persona: Persona, llm: LLM, *, refresh: bool = False, timeout: float | None = None
) -> dict:
    digest = source_hash(poi.description)
    cached = db.scalar(select(Narration).where(Narration.poi_id == poi.id, Narration.persona_id == persona.id))
    if cached and cached.source_hash == digest and not refresh:
        return _response(poi, persona, cached.sentences, cached.generated_by, cached.dropped, cached=True, ms=0)

    started = time.perf_counter()
    place = {
        "name": poi.name,
        "city": poi.city.name if poi.city else "",
        "province": poi.city.province if poi.city else "",
        "description": poi.description,
    }
    draft = narrate(place, persona, llm, timeout=timeout)
    ms = round((time.perf_counter() - started) * 1000)

    if draft.generated_by not in ("source-text", "none"):
        if cached is None:
            cached = Narration(poi_id=poi.id, persona_id=persona.id)
            db.add(cached)
        cached.source_hash = digest
        cached.sentences = draft.sentences
        cached.generated_by = draft.generated_by
        cached.dropped = draft.dropped
        db.commit()
    return _response(poi, persona, draft.sentences, draft.generated_by, draft.dropped, cached=False, ms=ms)


def _response(
    poi: Poi, persona: Persona, sentences: list[dict], generated_by: str, dropped: list, *, cached: bool, ms: int
) -> dict:
    status = "ok" if sentences else "no_source"
    return {
        "place_id": poi.id,
        "place_name": poi.name,
        "persona": persona.to_dict(),
        "status": status,
        "sentences": sentences,
        "text": " ".join(s["text"] for s in sentences),
        "generated_by": generated_by,
        "grounded_in_source": True,
        "dropped": dropped,
        "cached": cached,
        "duration_ms": ms,
        "source": {
            "title": poi.wiki_title or poi.name,
            "url": poi.wiki_url,
            "text": poi.description,
            "licence": "CC BY-SA 4.0" if poi.wiki_url else "",
        },
        "image": poi.image,
        "image_credit": poi.image_credit,
    }
