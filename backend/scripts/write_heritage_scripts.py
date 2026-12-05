"""Write the narration scripts for the historical trails with the local Ollama model.

Run from the backend folder (Ollama must be running):
    python -m scripts.write_heritage_scripts                     # sub-chapters without a current script
    python -m scripts.write_heritage_scripts --place lahore_fort # one place
    python -m scripts.write_heritage_scripts --force             # rewrite even if the sources did not change
    python -m scripts.write_heritage_scripts --places            # also every other QissaGo place (one story each)

Scripts are saved in data/heritage/scripts/<place>/<chapter>.json. Review them, set "status" to
"approved" if you like, and commit them. A script only gets a new version when its text changes.
"""

from __future__ import annotations

import argparse
import csv
import time

from app.core.config import BACKEND_DIR, get_settings
from app.heritage.catalog import MIN_POI_SOURCE, chapter_source, covered_pois, load_catalog, poi_place
from app.heritage.scripts import load_script, save_script, source_hash, write_script
from app.services.llm import OllamaLLM

SEED = BACKEND_DIR / "data" / "seed"


def poi_texts() -> dict[str, dict]:
    """QissaGo's own places data, as the app sees it (same rule as scripts/seed_db.py): the place's
    description from pois.csv, replaced by the Wikipedia summary in media.csv when there is one."""
    with (SEED / "pois.csv").open(encoding="utf-8", newline="") as f:
        places = {
            r["id"]: {"name": r["name"], "description": r["description"], "wiki_url": ""} for r in csv.DictReader(f)
        }
    with (SEED / "media.csv").open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["id"] in places:  # media.csv also holds cities ("city:lahore"); only places are narrated
                if r["description"]:
                    places[r["id"]]["description"] = r["description"]
                places[r["id"]]["wiki_url"] = r["wiki_url"]
    return places


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--place")
    parser.add_argument("--chapter")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--places", action="store_true", help="also every QissaGo place outside the trails")
    args = parser.parse_args()

    settings = get_settings()
    llm = OllamaLLM(settings.ollama_url, settings.ollama_model, settings.narration_timeout_seconds)
    pois = poi_texts()
    catalog = load_catalog()
    written = kept = empty = 0
    places = list(catalog.places.values())
    if args.places or (args.place and args.place not in catalog.places):
        covered = covered_pois(catalog)
        places += [
            poi_place(pid, poi["name"], "")
            for pid, poi in sorted(pois.items())
            if pid not in covered and len(poi["description"] or "") >= MIN_POI_SOURCE
        ]
    for place in places:
        if args.place and place.id != args.place:
            continue
        for chapter in place.chapters:
            if args.chapter and chapter.id != args.chapter:
                continue
            src = chapter_source(chapter, pois)
            previous = load_script(place.id, chapter.id)
            if previous and previous.source_hash == source_hash(src.text) and not args.force:
                kept += 1
                continue
            started = time.perf_counter()
            script = write_script(
                place, chapter, src.text, src.references, llm,
                previous=previous, timeout=settings.narration_timeout_seconds,
            )  # fmt: skip
            if script is None:
                print(f"  - {place.id}/{chapter.id}: no source text, nothing to narrate")
                empty += 1
                continue
            save_script(script)
            origins = [s["origin"] for s in script.sentences]
            print(
                f"  {place.id}/{chapter.id} v{script.version}: {origins.count('model')} model, "
                f"{origins.count('source')} source, {len(script.dropped)} dropped "
                f"({time.perf_counter() - started:.0f} s)"
            )
            written += 1
    print(f"\nWritten {written}, unchanged {kept}, without sources {empty}.")


if __name__ == "__main__":
    main()
