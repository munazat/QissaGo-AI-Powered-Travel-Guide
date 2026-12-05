"""Generate narration audio ahead of time - the only place speech is synthesised.

Run from the backend folder with the TTS environment (see requirements-tts.txt):
    .venv-tts\\Scripts\\python -m scripts.generate_audio --previews            # a sample for every voice
    .venv-tts\\Scripts\\python -m scripts.generate_audio --voices heart,michael --trails
    .venv-tts\\Scripts\\python -m scripts.generate_audio --voices heart --places   # every QissaGo place
    .venv-tts\\Scripts\\python -m scripts.generate_audio --pending              # what users asked for

Audio goes to static/audio/ and every file is recorded in the audio_assets table with its script version, voice, duration, size and the
start/end of each sentence. Existing audio for the same script text and voice is kept. The list of
recordings is written to data/narration/audio_manifest.json, so committed audio plays on any machine.
"""

from __future__ import annotations

import argparse
import hashlib
import time

import numpy as np
import soundfile as sf
from sqlalchemy import select

from app.core.config import BACKEND_DIR
from app.db.models import AudioAsset, Poi
from app.db.session import SessionLocal, create_tables
from app.heritage.audio_manifest import export_manifest
from app.heritage.catalog import MIN_POI_SOURCE, load_catalog, poi_place
from app.heritage.scripts import Script, load_script
from app.heritage.voices import Voice, load_voices, provider_for, spoken_text

AUDIO_DIR = BACKEND_DIR / "static" / "audio"
LEAD_IN_MS, TAIL_MS = 400, 700
PEAK = 0.89  # normalise every file to the same peak so voices and chapters play at one level


def silence(ms: int, rate: int) -> np.ndarray:
    return np.zeros(int(rate * ms / 1000), dtype="float32")


def render(parts: list[tuple[str, int]], voice: Voice, provider) -> tuple[np.ndarray, int, list[dict]]:
    """parts: (sentence, pause after in ms). Returns audio, sample rate and sentence timings."""
    rate = 24000
    pieces = []
    segments = []
    cursor = 0

    def add(a: np.ndarray) -> None:
        nonlocal cursor
        pieces.append(a)
        cursor += len(a)

    add(silence(LEAD_IN_MS, rate))
    for text, pause in parts:
        audio, rate = provider.synthesize(spoken_text(text), voice)
        audio = np.asarray(audio, dtype="float32")
        start = cursor
        add(audio)
        segments.append({"start_ms": round(start * 1000 / rate), "end_ms": round(cursor * 1000 / rate)})
        add(silence(pause, rate))
    add(silence(TAIL_MS, rate))
    out = np.concatenate(pieces)
    peak = float(np.abs(out).max()) if len(out) else 0.0
    if peak > 0:
        out = out * (PEAK / peak)
    return out, rate, segments


def save(db, target: str, version: int, text_hash: str, voice: Voice, parts: list[tuple[str, int]], provider,
         rel_path: str) -> AudioAsset:  # fmt: skip
    row = db.scalar(
        select(AudioAsset).where(
            AudioAsset.target == target, AudioAsset.script_version == version, AudioAsset.voice_id == voice.id
        )
    )
    file = BACKEND_DIR / rel_path.lstrip("/")
    if row and row.status == "ready" and row.text_hash == text_hash and file.exists():
        return row
    if row is None:
        row = AudioAsset(target=target, script_version=version, voice_id=voice.id)
        db.add(row)
    row.provider, row.text_hash, row.status, row.error = voice.provider, text_hash, "generating", ""
    db.commit()
    try:
        audio, rate, segments = render(parts, voice, provider)
        file.parent.mkdir(parents=True, exist_ok=True)
        sf.write(file, audio, rate, format="MP3")
        row.path, row.status = rel_path, "ready"
        row.duration_ms = round(len(audio) * 1000 / rate)
        row.size_bytes = file.stat().st_size
        row.segments = segments
    except Exception as exc:  # keep going; the row says what failed
        row.status, row.error = "failed", str(exc)[:500]
    db.commit()
    return row


def script_parts(script: Script) -> list[tuple[str, int]]:
    return [(s["text"], int(s.get("pause_ms", 400))) for s in script.sentences]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--voices", help="comma-separated voice ids (default: the default voice)")
    parser.add_argument("--previews", action="store_true", help="a preview sample for each voice")
    parser.add_argument("--trails", action="store_true", help="every trail sub-chapter")
    parser.add_argument("--places", action="store_true", help="every QissaGo place with a story")
    parser.add_argument("--place", help="one trail place or QissaGo place id")
    parser.add_argument("--pending", action="store_true", help="audio that users requested")
    args = parser.parse_args()

    create_tables()
    voices = load_voices()
    chosen = (
        [voices.voices[v] for v in args.voices.split(",")] if args.voices else [voices.voices[voices.default_voice]]
    )
    providers: dict[str, object] = {}

    def provider(voice: Voice):
        if voice.provider not in providers:
            providers[voice.provider] = provider_for(voice)
        return providers[voice.provider]

    catalog = load_catalog()
    jobs: list[tuple[str, Script, Voice]] = []  # (target, script, voice)
    with SessionLocal() as db:
        if args.previews:
            for voice in voices.voices.values() if not args.voices else chosen:
                started = time.perf_counter()
                row = save(db, "preview", 1, hashlib.sha256(voices.preview_text.encode()).hexdigest()[:16], voice, [(voices.preview_text, 0)],
                           provider(voice), f"/static/audio/previews/{voice.id}.mp3")  # fmt: skip
                print(f"  preview {voice.id}: {row.status} {row.duration_ms / 1000:.1f} s "
                      f"({time.perf_counter() - started:.0f} s) {row.error}")  # fmt: skip

        places = []
        if args.trails:
            places += list(catalog.places.values())
        if args.places:
            covered = {p.poi_id for p in catalog.places.values() if p.poi_id}
            for poi in db.scalars(select(Poi).order_by(Poi.id)):
                if poi.id not in covered and len(poi.description or "") >= MIN_POI_SOURCE:
                    places.append(poi_place(poi.id, poi.name, ""))
        if args.place:
            if args.place in catalog.places:
                places.append(catalog.places[args.place])
            elif poi := db.get(Poi, args.place):
                places.append(poi_place(poi.id, poi.name, ""))
        for place in places:
            for chapter in place.chapters:
                script = load_script(place.id, chapter.id)
                if script:
                    jobs += [(f"{place.id}/{chapter.id}", script, v) for v in chosen]

        if args.pending:
            for row in db.scalars(select(AudioAsset).where(AudioAsset.status.in_(["pending", "failed"]))):
                if row.target == "preview" or row.voice_id not in voices.voices:
                    continue
                place_id, _, chapter_id = row.target.partition("/")
                script = load_script(place_id, chapter_id)
                if script and script.version == row.script_version:
                    jobs.append((row.target, script, voices.voices[row.voice_id]))

        done = 0
        for target, script, voice in jobs:
            started = time.perf_counter()
            rel = f"/static/audio/narration/{target}/v{script.version}-{voice.id}.mp3"
            row = save(db, target, script.version, script.text_hash, voice, script_parts(script), provider(voice), rel)
            done += 1
            print(f"  [{done}/{len(jobs)}] {target} v{script.version} {voice.id}: {row.status} "
                  f"{row.duration_ms / 1000:.0f} s audio ({time.perf_counter() - started:.0f} s) {row.error}")  # fmt: skip

        # Keep the committed list of recordings in step, so the audio works after a git pull.
        print(f"  {export_manifest(db)} recordings listed in data/narration/audio_manifest.json")


if __name__ == "__main__":
    main()
