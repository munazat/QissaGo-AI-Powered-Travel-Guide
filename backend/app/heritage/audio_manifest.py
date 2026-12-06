"""A committed list of the narration audio that exists, so recordings travel with the repository.

Audio files are generated on one machine (scripts/generate_audio.py) and recorded in that
machine's audio_assets table. This list, data/narration/audio_manifest.json, carries those records
to every other machine: the API registers any listed file that exists on disk and is missing from
the database. Nothing is synthesised and nothing is claimed for a file that is not there.

    python -m scripts.export_audio_manifest     # after generating audio, before committing it
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR
from app.db.models import AudioAsset

from .voices import NARRATION_DATA

MANIFEST_FILE = NARRATION_DATA / "audio_manifest.json"
FIELDS = ("target", "script_version", "voice_id", "provider", "text_hash", "path", "duration_ms", "size_bytes",
          "segments")  # fmt: skip


def _file(path: str) -> Path:
    return BACKEND_DIR / path.lstrip("/")


def export_manifest(db: Session, path: Path = MANIFEST_FILE) -> int:
    """Writes every ready recording whose file exists. Returns how many."""
    rows = db.scalars(select(AudioAsset).where(AudioAsset.status == "ready").order_by(AudioAsset.target,
                      AudioAsset.voice_id, AudioAsset.script_version))  # fmt: skip
    entries = [{f: getattr(r, f) for f in FIELDS} for r in rows if r.path and _file(r.path).exists()]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"audio": entries}, indent=1) + "\n", encoding="utf-8")
    return len(entries)


def sync_manifest(db: Session, path: Path = MANIFEST_FILE) -> int:
    """Registers listed recordings this database does not know yet. Returns how many were added."""
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0  # an unreadable list registers nothing; existing audio is unaffected
    entries = [
        e for e in (data.get("audio", []) if isinstance(data, dict) else [])
        if isinstance(e, dict) and all(isinstance(e.get(f), (str, int)) for f in ("target", "script_version", "voice_id", "path"))
    ]  # fmt: skip
    known = {
        (r.target, r.script_version, r.voice_id): r
        for r in db.scalars(select(AudioAsset).where(AudioAsset.target.in_({e["target"] for e in entries})))
    } if entries else {}  # fmt: skip
    added = 0
    for e in entries:
        if not _file(e["path"]).exists():
            continue  # listed but not on this machine: stays "not generated"
        row = known.get((e["target"], e["script_version"], e["voice_id"]))
        if row is not None and row.status == "ready":
            continue
        if row is None:
            row = AudioAsset(target=e["target"], script_version=e["script_version"], voice_id=e["voice_id"])
            db.add(row)
        for f in FIELDS:
            setattr(row, f, e[f])
        row.status, row.error = "ready", ""
        added += 1
    if added:
        db.commit()
    return added
