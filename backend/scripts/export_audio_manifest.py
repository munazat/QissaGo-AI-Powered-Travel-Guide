"""Write data/narration/audio_manifest.json from this machine's generated audio.

Run from the backend folder after generating audio, then commit the manifest and static/audio/:
    python -m scripts.export_audio_manifest
"""

from __future__ import annotations

from app.db.session import SessionLocal, create_tables
from app.heritage.audio_manifest import MANIFEST_FILE, export_manifest


def main() -> None:
    create_tables()
    with SessionLocal() as db:
        count = export_manifest(db)
    print(f"{count} recordings listed in {MANIFEST_FILE}")


if __name__ == "__main__":
    main()
