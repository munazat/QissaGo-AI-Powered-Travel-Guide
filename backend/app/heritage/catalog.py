"""Historical trails: Trail -> Place (main chapter) -> Sub-chapter, read from data files.

  data/heritage/catalog.json       what exists: trails, places, sub-chapters and their sources
  data/heritage/sources/*.json     Wikipedia snapshots (text by section, revision, licence), made by
                                   scripts/fetch_heritage_sources.py

Nothing here is hardcoded: a new place or sub-chapter is a new entry in catalog.json.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.core.config import BACKEND_DIR

HERITAGE_DIR = BACKEND_DIR / "data" / "heritage"
CATALOG_FILE = HERITAGE_DIR / "catalog.json"
SOURCES_DIR = HERITAGE_DIR / "sources"
LICENCE = "CC BY-SA 4.0"


@dataclass(frozen=True)
class SourceRef:
    page: str = ""  # Wikipedia page title
    sections: tuple[str, ...] = ()  # "" is the lead; empty tuple means the whole article body
    mentions: tuple[str, ...] = ()  # keep only paragraphs mentioning one of these
    poi: str = ""  # or: a place in QissaGo's own places data


@dataclass(frozen=True)
class Chapter:
    id: str
    title: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class Place:
    id: str
    title: str
    location: str
    page: str
    poi_id: str
    chapters: tuple[Chapter, ...]

    def chapter(self, chapter_id: str) -> Chapter | None:
        return next((c for c in self.chapters if c.id == chapter_id), None)


@dataclass(frozen=True)
class Trail:
    id: str
    title: str
    region: str
    tagline: str
    place_ids: tuple[str, ...]


@dataclass
class Catalog:
    trails: list[Trail]
    places: dict[str, Place]
    version: int = 1
    trail_of: dict[str, str] = field(default_factory=dict)

    def trail(self, trail_id: str) -> Trail | None:
        return next((t for t in self.trails if t.id == trail_id), None)


def _source(d: dict) -> SourceRef:
    return SourceRef(
        page=d.get("page", ""),
        sections=tuple(d.get("sections", ())),
        mentions=tuple(d.get("mentions", ())),
        poi=d.get("poi", ""),
    )


def parse_catalog(data: dict) -> Catalog:
    places = {}
    for p in data["places"]:
        chapters = tuple(
            Chapter(c["id"], c["title"], tuple(_source(s) for s in c.get("sources", []))) for c in p["chapters"]
        )
        ids = [c.id for c in chapters]
        if len(ids) != len(set(ids)):
            raise ValueError(f"Duplicate sub-chapter id in {p['id']}")
        places[p["id"]] = Place(p["id"], p["title"], p.get("location", ""), p["page"], p.get("poi_id", ""), chapters)
    trails = [
        Trail(t["id"], t["title"], t.get("region", ""), t.get("tagline", ""), tuple(t["places"]))
        for t in data["trails"]
    ]
    trail_of = {}
    for t in trails:
        for pid in t.place_ids:
            if pid not in places:
                raise ValueError(f"Trail {t.id} lists unknown place {pid}")
            trail_of[pid] = t.id
    return Catalog(trails, places, data.get("version", 1), trail_of)


@lru_cache(maxsize=1)
def load_catalog(path: Path = CATALOG_FILE) -> Catalog:
    return parse_catalog(json.loads(path.read_text(encoding="utf-8")))


STORY_CHAPTER = "story"
MIN_POI_SOURCE = 40  # characters of stored description needed to narrate a place at all


@lru_cache(maxsize=1)
def place_sources(path: Path = CATALOG_FILE) -> dict[str, str]:
    """QissaGo place id -> Wikipedia article to narrate it from, where its stored description is
    not about the place (catalog.json "place_sources")."""
    data = json.loads(path.read_text(encoding="utf-8")).get("place_sources", {})
    return {k: v for k, v in data.items() if not k.startswith("_")}


def poi_place(poi_id: str, name: str, location: str) -> Place:
    """Every QissaGo place with a stored description is narrated as a one-chapter story,
    from its own places data, with the same script and audio pipeline as the trails."""
    page = place_sources().get(poi_id)
    source = SourceRef(page=page, sections=("",)) if page else SourceRef(poi=poi_id)
    return Place(poi_id, name, location, page or "", poi_id, (Chapter(STORY_CHAPTER, name, (source,)),))


def covered_pois(catalog: Catalog) -> dict[str, str]:
    """QissaGo place id -> trail place id, for places the trails narrate in depth."""
    return {p.poi_id: p.id for p in catalog.places.values() if p.poi_id}


def resolve_place(catalog: Catalog, place_id: str, pois: dict[str, dict]) -> Place | None:
    """A trail place, or a QissaGo place (by its id) that has enough source text."""
    if place_id in catalog.places:
        return catalog.places[place_id]
    poi = pois.get(place_id)
    if poi and len(poi.get("description") or "") >= MIN_POI_SOURCE:
        return poi_place(place_id, poi["name"], poi.get("location", ""))
    return None


# ----------------------------------------------------------------------------- source snapshots


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")


def snapshot_path(page: str) -> Path:
    return SOURCES_DIR / f"{slug(page)}.json"


@lru_cache(maxsize=64)
def load_snapshot(page: str) -> dict | None:
    """{title, url, revision, fetched_on, licence, sections: [[heading, text], ...], image, image_credit}"""
    path = snapshot_path(page)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def split_sections(plaintext: str) -> list[tuple[str, str]]:
    """Wikipedia plaintext extract -> [(heading, text)], lead first with heading ""."""
    parts = re.split(r"\n\n?(={2,}) (.+?) ={2,}\n", "\n" + (plaintext or ""))
    out = [("", parts[0].strip())]
    for i in range(1, len(parts) - 2, 3):
        out.append((parts[i + 1].strip(), parts[i + 2].strip()))
    return [(h, t) for h, t in out if t]


SKIP_SECTIONS = {
    "see also",
    "references",
    "notes",
    "footnotes",
    "bibliography",
    "sources",
    "external links",
    "further reading",
    "gallery",
    "published sources",
    "websites",
}


def select_text(snapshot: dict, ref: SourceRef) -> str:
    sections = [(h, t) for h, t in snapshot.get("sections", []) if h.lower() not in SKIP_SECTIONS]
    if ref.sections:
        wanted = {s.lower() for s in ref.sections}
        sections = [(h, t) for h, t in sections if h.lower() in wanted]
    paragraphs = [p.strip() for _, t in sections for p in t.split("\n") if len(p.strip()) > 40]
    if not ref.mentions:
        return "\n".join(paragraphs)
    # Only the sentences about the subject, plus a following sentence that clearly continues it.
    words = [m.lower() for m in ref.mentions]
    kept = []
    for p in paragraphs:
        sentences = re.split(r"(?<=[.!?])\s+", p)
        for i, s in enumerate(sentences):
            if any(re.search(rf"\b{re.escape(w)}", s.lower()) for w in words):
                kept.append(s)
                nxt = sentences[i + 1] if i + 1 < len(sentences) else ""
                if CONTINUES.match(nxt) and not any(w in nxt.lower() for w in words):
                    kept.append(nxt)
    return "\n".join(dict.fromkeys(kept))


CONTINUES = re.compile(r"^(It|Its|This|These|They|Their|He|She|The (?:gate|structure|building|pavilion|hall))\b")


@dataclass
class ChapterSource:
    text: str
    references: list[dict]  # [{title, url, revision, licence}]


def chapter_source(chapter: Chapter, poi_text: dict[str, dict] | None = None) -> ChapterSource:
    """All source text for a sub-chapter, with a reference for each source that contributed.
    `poi_text` maps QissaGo place ids to {"name", "description", "wiki_url"} for {"poi": ...} sources."""
    texts, refs = [], []
    for ref in chapter.sources:
        if ref.poi:
            poi = (poi_text or {}).get(ref.poi)
            if poi and poi.get("description"):
                texts.append(poi["description"])
                refs.append(
                    {
                        "title": f"QissaGo places data: {poi['name']}",
                        "url": poi.get("wiki_url", ""),
                        "revision": None,
                        "licence": LICENCE if poi.get("wiki_url") else "",
                    }
                )
            continue
        snap = load_snapshot(ref.page)
        if not snap:
            continue
        text = select_text(snap, ref)
        if text:
            texts.append(text)
            refs.append(
                {
                    "title": snap["title"],
                    "url": snap["url"],
                    "revision": snap["revision"],
                    "licence": snap.get("licence", LICENCE),
                }
            )
    return ChapterSource("\n".join(texts), refs)
