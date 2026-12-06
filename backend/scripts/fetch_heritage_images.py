"""Download the photos for narration: sub-chapters and narrated places that have none.

Run from the backend folder (needs internet):
    python -m scripts.fetch_heritage_images

- Sub-chapters: the Wikimedia Commons file named in data/heritage/images.json -> chapters.
- Places: every narrated QissaGo place without a photo gets the main photo of its own Wikipedia
  article (pois.csv `wiki_title`), if that article has one. Places whose article has no photo, or
  that have no article, keep their placeholder: no photo is guessed.
Photos go to static/images/heritage/; author and licence are recorded in images.json (Wikimedia
requires credit). Commit images.json and the photos.
"""

from __future__ import annotations

import csv
import json
import re
import time

from app.core.config import BACKEND_DIR
from app.heritage.catalog import MIN_POI_SOURCE, covered_pois, load_catalog, place_sources
from scripts.fetch_wikipedia import API, IMG_DIR, get, image_credit, page_info, save_image
from scripts.write_heritage_scripts import poi_texts

IMAGES_FILE = BACKEND_DIR / "data" / "heritage" / "images.json"


def file_url(file_name: str) -> str | None:
    params = {"action": "query", "format": "json", "formatversion": 2, "titles": f"File:{file_name}",
              "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 1600}  # fmt: skip
    pages = get(API, params).json().get("query", {}).get("pages", [])
    info = (pages[0].get("imageinfo") or [{}])[0] if pages else {}
    return info.get("thumburl") or info.get("url")


GENERIC = {"the", "of", "and", "park", "lake", "museum", "mosque", "church", "fort", "tomb", "shrine", "temple",
           "garden", "gardens", "national", "pakistan", "lahore", "karachi", "islamabad", "peshawar", "multan"}  # fmt: skip


def named_photo(title: str, name: str) -> str:
    """A photo used in the article whose file name contains the place's distinctive words."""
    params = {"action": "query", "format": "json", "formatversion": 2, "titles": title, "redirects": 1,
              "prop": "images", "imlimit": 100}  # fmt: skip
    pages = get(API, params).json().get("query", {}).get("pages", [])
    files = [i["title"][5:] for i in (pages[0].get("images", []) if pages else [])]
    words = [w for w in re.findall(r"[a-z]+", name.lower()) if len(w) > 3 and w not in GENERIC]
    for f in files:
        low = f.lower()
        if low.endswith((".jpg", ".jpeg", ".png")) and words and all(w in low for w in words):
            return f
    return ""


def main() -> None:
    data = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))
    records = data.setdefault("records", {})

    for target, file_name in data["chapters"].items():
        rel = f"/static/images/heritage/chapters/{target.replace('/', '__')}.jpg"
        if target in records and (BACKEND_DIR / rel.lstrip("/")).exists():
            continue
        url = file_url(file_name)
        if url and save_image(url, IMG_DIR / "heritage" / "chapters" / f"{target.replace('/', '__')}.jpg"):
            credit, licence = image_credit(file_name)
            records[target] = {"image": rel, "file": file_name, "credit": credit, "licence": licence}
            print(f"  {target}: {credit} ({licence})")
        else:
            print(f"  ! {target}: could not download {file_name}")
        time.sleep(1)

    # Narrated places without a photo: the main photo of their own Wikipedia article.
    with (BACKEND_DIR / "data" / "seed" / "media.csv").open(encoding="utf-8", newline="") as f:
        has_photo = {r["id"] for r in csv.DictReader(f) if r["image"]}
    with (BACKEND_DIR / "data" / "seed" / "pois.csv").open(encoding="utf-8", newline="") as f:
        titles = {r["id"]: r["wiki_title"] for r in csv.DictReader(f)}
    covered = covered_pois(load_catalog())
    for pid, poi in sorted(poi_texts().items()):
        if pid in covered or pid in has_photo or len(poi["description"] or "") < MIN_POI_SOURCE:
            continue
        rel = f"/static/images/heritage/places/{pid}.jpg"
        if pid in records and (BACKEND_DIR / rel.lstrip("/")).exists():
            continue
        title = place_sources().get(pid) or titles.get(pid, "")
        page = page_info(title) if title else None
        thumb = ((page or {}).get("thumbnail") or {}).get("source")
        file_name = (page or {}).get("pageimage", "")
        if not thumb and title:
            # The article names no main photo: take one of its own photos whose file name names the place.
            file_name = named_photo(title, poi["name"])
            thumb = file_url(file_name) if file_name else None
        if thumb and save_image(thumb, IMG_DIR / "heritage" / "places" / f"{pid}.jpg"):
            credit, licence = image_credit(file_name)
            records[pid] = {"image": rel, "file": file_name, "credit": credit, "licence": licence}
            print(f"  {pid}: {file_name} - {credit} ({licence})")
        else:
            print(f"  - {pid}: no photo of it on Wikipedia, keeps its placeholder")
        time.sleep(1)

    IMAGES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{len(records)} photos recorded in {IMAGES_FILE}")


if __name__ == "__main__":
    main()
