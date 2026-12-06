"""Historical trails and narrator voices (Iteration 3 narration, UC-16/UC-17).

GET  /narration/voices                                         narrator voices with previews
GET  /heritage/trails                                          trails with their places
GET  /heritage/places                                          every other narrated QissaGo place
GET  /heritage/places/{place_id}?voice=                        a place, its sub-chapters, audio status
GET  /heritage/places/{place_id}/chapters/{chapter_id}?voice=  script, sources and audio
POST /heritage/places/{place_id}/chapters/{chapter_id}/audio?voice=   ask for audio not generated yet
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.heritage import service
from app.heritage.audio_manifest import sync_manifest
from app.heritage.catalog import MIN_POI_SOURCE, covered_pois, load_catalog, poi_place
from app.heritage.voices import Voice, load_voices, offered

from .deps import current_user

router = APIRouter(tags=["heritage"])

_synced = False


def audio_db(db: Session = Depends(get_db)) -> Session:
    """The database session, with committed recordings (audio_manifest.json) registered once per
    server process - so audio pulled from GitHub plays without running the generator."""
    global _synced
    if not _synced:
        sync_manifest(db)
        _synced = True
    return db


def _voice(voice_id: str | None) -> Voice:
    """The narrator asked for (any case; blank means the default). Only offered narrators."""
    voices = load_voices()
    narrators = {v.id: v for v in offered(voices)}
    v = narrators.get((voice_id or "").strip().lower() or voices.default_voice)
    if v is None:
        raise HTTPException(422, f"Unknown narrator. Choose one of: {', '.join(narrators)}")
    return v


def _place(db: Session, place_id: str):
    catalog = load_catalog()
    pois = service.poi_index(db)
    place = service.find_place(catalog, place_id, pois)
    if place is None:
        raise HTTPException(404, "No narration for this place")
    return catalog, place, pois


@router.get("/narration/voices")
def voices(_: User = Depends(current_user), db: Session = Depends(audio_db)) -> dict:
    return service.voices_out(db, load_voices())


@router.get("/heritage/trails")
def trails(_: User = Depends(current_user), db: Session = Depends(audio_db)) -> list[dict]:
    catalog = load_catalog()
    pois = service.poi_index(db)
    return [
        {
            "id": t.id,
            "title": t.title,
            "region": t.region,
            "tagline": t.tagline,
            "places": [service.place_summary(catalog, catalog.places[p], pois) for p in t.place_ids],
        }
        for t in catalog.trails
    ]


@router.get("/heritage/places")
def places(
    city: str | None = Query(None, max_length=40), _: User = Depends(current_user), db: Session = Depends(audio_db)
) -> list[dict]:
    """QissaGo places not covered by a trail, each narrated as a one-chapter story."""
    catalog = load_catalog()
    covered = covered_pois(catalog)
    pois = service.poi_index(db)
    out = []
    for pid, poi in sorted(pois.items(), key=lambda kv: (kv[1]["location"], kv[1]["name"])):
        if pid in covered or len(poi["description"] or "") < MIN_POI_SOURCE or (city and poi["city_id"] != city):
            continue
        out.append({**service.place_summary(catalog, poi_place(pid, poi["name"], poi["location"]), pois),
                    "city_id": poi["city_id"], "category": poi["category"]})  # fmt: skip
    return out


@router.get("/heritage/places/{place_id}")
def place(
    place_id: str, voice: str | None = None, _: User = Depends(current_user), db: Session = Depends(audio_db)
) -> dict:
    catalog, p, pois = _place(db, place_id)
    return service.place_detail(db, catalog, p, pois, _voice(voice))


@router.get("/heritage/places/{place_id}/chapters/{chapter_id}")
def chapter(
    place_id: str,
    chapter_id: str,
    voice: str | None = None,
    _: User = Depends(current_user),
    db: Session = Depends(audio_db),
) -> dict:
    _, p, pois = _place(db, place_id)
    out = service.chapter_detail(db, p, chapter_id, _voice(voice), pois)
    if out is None:
        raise HTTPException(404, "No such sub-chapter")
    return out


@router.post("/heritage/places/{place_id}/chapters/{chapter_id}/audio")
def request_audio(
    place_id: str,
    chapter_id: str,
    voice: str | None = None,
    _: User = Depends(current_user),
    db: Session = Depends(audio_db),
) -> dict:
    _, p, _ = _place(db, place_id)
    out = service.request_audio(db, p, chapter_id, _voice(voice))
    if out is None:
        raise HTTPException(404, "This sub-chapter has no script yet")
    return out
