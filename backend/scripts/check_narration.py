"""Is the narration complete? Lists every script, place and recording that is missing.

Run from the backend folder:
    python -m scripts.check_narration
Exits with an error when anything is missing, so it can gate a release.
"""

from __future__ import annotations

import sys

from sqlalchemy import select

from app.db.models import AudioAsset
from app.db.session import SessionLocal, create_tables
from app.heritage.audio_manifest import sync_manifest
from app.heritage.catalog import MIN_POI_SOURCE, covered_pois, load_catalog
from app.heritage.scripts import current_versions
from app.heritage.service import coverage, poi_index
from app.heritage.voices import load_voices, offered


def main() -> None:
    create_tables()
    catalog = load_catalog()
    narrators = offered(load_voices())
    versions = current_versions()
    problems = []
    with SessionLocal() as db:
        sync_manifest(db)
        pois = poi_index(db)
        covered = covered_pois(catalog)
        for place in catalog.places.values():
            for ch in place.chapters:
                if f"{place.id}/{ch.id}" not in versions:
                    problems.append(f"no script: {place.id}/{ch.id}")
        for pid, poi in pois.items():
            if (
                pid not in covered
                and len(poi["description"] or "") >= MIN_POI_SOURCE
                and f"{pid}/story" not in versions
            ):
                problems.append(f"no story: {pid}")
        ready = {
            (r.target, r.script_version, r.voice_id)
            for r in db.scalars(select(AudioAsset).where(AudioAsset.status == "ready"))
        }
        for v in narrators:
            if ("preview", 1, v.id) not in ready:
                problems.append(f"no preview: {v.id}")
            for target, version in versions.items():
                if (target, version, v.id) not in ready:
                    problems.append(f"no audio: {target} v{version} in {v.id}")
        recorded, total = coverage(db, [v.id for v in narrators])
    print(f"{total} scripts; narrators: " + ", ".join(f"{v.name} {recorded[v.id]}/{total}" for v in narrators))
    if problems:
        print(f"{len(problems)} missing:")
        for p in problems[:40]:
            print("  " + p)
        sys.exit(1)
    print("Narration complete: every place has a story and every narrator has read all of them.")


if __name__ == "__main__":
    main()
