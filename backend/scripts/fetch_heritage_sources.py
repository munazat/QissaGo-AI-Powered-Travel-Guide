"""Fetch the Wikipedia articles that the historical trails narrate from - ONCE.

Run from the backend folder (needs internet):
    python -m scripts.fetch_heritage_sources            # only pages not fetched yet
    python -m scripts.fetch_heritage_sources --force    # fetch everything again

For every page named in data/heritage/catalog.json it saves data/heritage/sources/<page>.json:
the article text split by section, its revision id (so every script can cite the exact version),
URL and licence. Places that are not in QissaGo's places data also get a photo in
static/images/heritage/<place>.jpg with its author and licence. Commit these files like media.csv.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import time

from app.heritage.catalog import (
    CATALOG_FILE,
    LICENCE,
    SOURCES_DIR,
    parse_catalog,
    place_sources,
    snapshot_path,
    split_sections,
)
from scripts.fetch_wikipedia import API, IMG_DIR, get, image_credit, save_image


def fetch_page(title: str) -> dict | None:
    params = {
        "action": "query",
        "format": "json",
        "formatversion": 2,
        "redirects": 1,
        "titles": title,
        "prop": "extracts|info|pageimages",
        "explaintext": 1,
        "inprop": "url",
        "piprop": "thumbnail|name",
        "pithumbsize": 1600,
    }
    r = get(API, params)
    r.raise_for_status()
    pages = r.json().get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return None
    p = pages[0]
    return {
        "title": p["title"],
        "requested_as": title,
        "url": p.get("fullurl", ""),
        "revision": p.get("lastrevid"),
        "fetched_on": dt.date.today().isoformat(),
        "licence": LICENCE,
        "sections": split_sections(p.get("extract", "")),
        "thumbnail": (p.get("thumbnail") or {}).get("source", ""),
        "page_image": p.get("pageimage", ""),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    catalog = parse_catalog(json.loads(CATALOG_FILE.read_text(encoding="utf-8")))

    pages: list[str] = []
    for place in catalog.places.values():
        for title in [place.page] + [s.page for c in place.chapters for s in c.sources if s.page]:
            if title not in pages:
                pages.append(title)
    for title in place_sources().values():  # QissaGo places narrated from another article
        if title not in pages:
            pages.append(title)

    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    missing = []
    for title in pages:
        path = snapshot_path(title)
        if path.exists() and not args.force:
            continue
        print(f"Fetching {title}")
        snap = fetch_page(title)
        if snap is None:
            print(f"  ! no Wikipedia page named '{title}'")
            missing.append(title)
            continue
        path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        time.sleep(1.0)  # be polite to Wikipedia

    # A photo for each place that QissaGo's places data does not already have.
    for place in catalog.places.values():
        if place.poi_id:
            continue
        dest = IMG_DIR / "heritage" / f"{place.id}.jpg"
        snap_file = snapshot_path(place.page)
        if dest.exists() or not snap_file.exists():
            continue
        snap = json.loads(snap_file.read_text(encoding="utf-8"))
        if snap.get("thumbnail") and save_image(snap["thumbnail"], dest):
            snap["image"] = f"/static/images/heritage/{place.id}.jpg"
            snap["image_credit"], snap["image_license"] = image_credit(snap.get("page_image", ""))
            snap_file.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"  photo for {place.title}: {snap['image_credit']} ({snap['image_license']})")
            time.sleep(1.0)

    print(f"\nDone. {len(pages) - len(missing)} of {len(pages)} pages saved in {SOURCES_DIR}.")
    if missing:
        print("Not found (fix the title in catalog.json):", ", ".join(missing))


if __name__ == "__main__":
    main()
