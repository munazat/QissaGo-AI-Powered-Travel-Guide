"""Reads trails, places, scripts and audio for the API. Never synthesises speech."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AudioAsset, City, Poi
from app.narration.grounding import split_sentences, spoken_source

from .catalog import Catalog, Place, covered_pois, load_snapshot, resolve_place
from .scripts import current_versions, load_script
from .voices import Voice, VoiceCatalog, offered


def poi_index(db: Session) -> dict[str, dict]:
    rows = db.execute(select(Poi, City.name).join(City, Poi.city_id == City.id)).all()
    return {
        p.id: {
            "name": p.name,
            "description": p.description,
            "wiki_url": p.wiki_url,
            "location": city,
            "city_id": p.city_id,
            "image": p.image,
            "image_credit": p.image_credit,
            "category": p.category,
        }
        for p, city in rows
    }


def find_place(catalog: Catalog, place_id: str, pois: dict[str, dict]) -> Place | None:
    """A trail place, or a QissaGo place. A QissaGo place that a trail covers opens the trail place."""
    trail_place = covered_pois(catalog).get(place_id)
    return resolve_place(catalog, trail_place or place_id, pois)


def place_media(place: Place, pois: dict[str, dict]) -> dict:
    poi = pois.get(place.poi_id) or {}
    snap = load_snapshot(place.page) if place.page else None
    if snap:
        lead = next((t for h, t in snap["sections"] if h == ""), "")
        intro = " ".join(split_sentences(spoken_source(lead))[:2])
    else:
        intro = poi.get("description", "")
    return {
        "intro": intro,
        "image": poi.get("image") or (snap or {}).get("image", ""),
        "image_credit": poi.get("image_credit") or (snap or {}).get("image_credit", ""),
        "location": place.location or poi.get("location", ""),
        "source_url": (snap or {}).get("url") or poi.get("wiki_url", ""),
    }


def place_summary(catalog: Catalog, place: Place, pois: dict[str, dict]) -> dict:
    media = place_media(place, pois)
    return {
        "id": place.id,
        "title": place.title,
        "location": media["location"],
        "intro": media["intro"],
        "image": media["image"],
        "image_credit": media["image_credit"],
        "trail_id": catalog.trail_of.get(place.id, ""),
        "chapter_count": len(place.chapters),
    }


def audio_rows(db: Session, targets: list[str], voice_id: str) -> dict[tuple[str, int], AudioAsset]:
    if not targets:
        return {}
    rows = db.scalars(select(AudioAsset).where(AudioAsset.target.in_(targets), AudioAsset.voice_id == voice_id))
    return {(r.target, r.script_version): r for r in rows}


def audio_out(row: AudioAsset | None) -> dict:
    """Status of one audio file. Only "ready" audio has a URL; nothing is pretended."""
    if row is None:
        return {"status": "not_generated", "url": "", "duration_ms": 0, "segments": []}
    ready = row.status == "ready"
    return {
        "status": row.status,
        "url": row.path if ready else "",
        "duration_ms": row.duration_ms if ready else 0,
        "segments": row.segments if ready else [],
    }


def place_detail(db: Session, catalog: Catalog, place: Place, pois: dict[str, dict], voice: Voice) -> dict:
    targets = [f"{place.id}/{c.id}" for c in place.chapters]
    rows = audio_rows(db, targets, voice.id)
    chapters = []
    for c in place.chapters:
        script = load_script(place.id, c.id)
        row = rows.get((f"{place.id}/{c.id}", script.version)) if script else None
        chapters.append(
            {
                "id": c.id,
                "title": c.title,
                "has_script": script is not None,
                "script_version": script.version if script else 0,
                "audio": audio_out(row) if script else {**audio_out(None), "status": "no_script"},
            }
        )
    trail = catalog.trail(catalog.trail_of.get(place.id, ""))
    return {
        **place_summary(catalog, place, pois),
        "trail_title": trail.title if trail else "",
        "voice": voice.public(),
        "chapters": chapters,
    }


def chapter_detail(db: Session, place: Place, chapter_id: str, voice: Voice) -> dict | None:
    chapter = place.chapter(chapter_id)
    if chapter is None:
        return None
    script = load_script(place.id, chapter.id)
    out = {
        "place_id": place.id,
        "place_title": place.title,
        "id": chapter.id,
        "title": chapter.title,
        "voice": voice.public(),
        "script": None,
        "audio": {**audio_out(None), "status": "no_script"},
    }
    if script is None:
        return out
    out["script"] = {
        "version": script.version,
        "status": script.status,
        "generated_by": script.generated_by,
        "written_on": script.written_on,
        "sentences": [{"text": s["text"], "origin": s["origin"], "role": s["role"]} for s in script.sentences],
        "references": script.references,
    }
    target = f"{place.id}/{chapter.id}"
    row = audio_rows(db, [target], voice.id).get((target, script.version))
    out["audio"] = audio_out(row)
    return out


def request_audio(db: Session, place: Place, chapter_id: str, voice: Voice) -> dict | None:
    """Asks for audio that does not exist yet. The offline generator picks up pending rows."""
    script = load_script(place.id, chapter_id)
    if script is None or place.chapter(chapter_id) is None:
        return None
    target = f"{place.id}/{chapter_id}"
    row = audio_rows(db, [target], voice.id).get((target, script.version))
    if row is None:
        row = AudioAsset(target=target, script_version=script.version, voice_id=voice.id, provider=voice.provider,
                         text_hash=script.text_hash, status="pending")  # fmt: skip
        db.add(row)
        db.commit()
    return audio_out(row)


def coverage(db: Session, voice_ids: list[str]) -> tuple[dict[str, int], int]:
    """How many current scripts each voice has ready audio for, and how many scripts there are."""
    versions = current_versions()
    counts = dict.fromkeys(voice_ids, 0)
    rows = db.execute(
        select(AudioAsset.target, AudioAsset.script_version, AudioAsset.voice_id).where(
            AudioAsset.status == "ready", AudioAsset.voice_id.in_(voice_ids), AudioAsset.target != "preview"
        )
    )
    for target, version, voice_id in rows:
        if versions.get(target) == version:
            counts[voice_id] += 1
    return counts, len(versions)


def voices_out(db: Session, voices: VoiceCatalog) -> dict:
    """The offered narrators. One is available when its preview and every story are recorded."""
    narrators = offered(voices)
    previews = {r.voice_id: r for r in db.scalars(select(AudioAsset).where(AudioAsset.target == "preview"))}
    recorded, total = coverage(db, [v.id for v in narrators])
    out = []
    for v in narrators:
        preview = audio_out(previews.get(v.id))
        done = recorded[v.id]
        out.append({**v.public(), "preview": preview, "recorded": done, "total": total,
                    "available": preview["status"] == "ready" and done == total})  # fmt: skip
    return {
        "default_voice": voices.default_voice,
        "voices": out,
        "providers": {
            k: {"name": p.get("name", k), "markup": p.get("markup", {})} for k, p in voices.providers.items()
        },
    }
