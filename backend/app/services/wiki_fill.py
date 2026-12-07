"""Fills a missing photo or description for a place at plan time from Wikipedia (free, no key).

Answers are cached on disk (7 days, like the map lookups). Lookups run side by side with a
time limit, so a slow or missing connection never holds up the plans: a place that is not
filled keeps the app's placeholder. A photo is used only when its author and licence are known.
"""

from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import quote, unquote

import requests

from app.core.config import get_settings
from app.services import osm

WIKI_SECONDS = 6  # longest wait for all lookups of one plan request
WORKERS = 4
SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/{}"
API = "https://en.wikipedia.org/w/api.php"
TEXT_LICENSE = "CC BY-SA 4.0"  # Wikipedia text


def _title(stop: dict) -> str:
    url = stop.get("wiki_url") or ""
    if "/wiki/" in url:
        return unquote(url.rsplit("/wiki/", 1)[1])
    return " ".join((stop.get("name") or "").split()).replace(" ", "_")


def _plain(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", value or "")).split())


def _short(text: str, sentences: int = 2) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(parts[:sentences])


def _image_licence(file_url: str, timeout: float) -> tuple[str, str]:
    """(author, licence) of a Commons file, from its page on the Wikipedia API."""
    name = unquote(file_url.rsplit("/", 1)[-1])
    r = requests.get(
        API,
        params={
            "action": "query",
            "titles": f"File:{name}",
            "prop": "imageinfo",
            "iiprop": "extmetadata",
            "format": "json",
        },
        headers=osm.HEADERS,
        timeout=timeout,
    )
    r.raise_for_status()
    pages = r.json().get("query", {}).get("pages", {})
    meta = next(iter(pages.values()), {}).get("imageinfo", [{}])[0].get("extmetadata", {})
    return _plain(meta.get("Artist", {}).get("value", "")), _plain(meta.get("LicenseShortName", {}).get("value", ""))


def fetch(title: str) -> dict:
    """What Wikipedia has for one title: {} when there is no such page."""
    timeout = get_settings().osm_timeout_seconds
    r = requests.get(SUMMARY.format(quote(title, safe="")), headers=osm.HEADERS, timeout=timeout)
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    data = r.json()
    if data.get("type") == "disambiguation":
        return {}
    page = data.get("content_urls", {}).get("desktop", {}).get("page", "")
    out = {"page": page, "description": _short(data.get("extract", ""))}
    thumb = (data.get("thumbnail") or {}).get("source", "")
    original = (data.get("originalimage") or {}).get("source", "")
    if thumb and original:
        author, licence = _image_licence(original, timeout)
        if licence:  # no licence, no photo
            out.update(image=re.sub(r"/\d+px-", "/800px-", thumb), author=author, licence=licence)
    return out


def lookup(title: str) -> dict:
    """Cached fetch. Raises when Wikipedia is not reachable and nothing is cached."""
    found = osm.cached(f"wiki|{title}", lambda: [fetch(title)])
    return found[0] if found else {}


def apply(stop: dict, found: dict) -> bool:
    """Fills what the stop is missing. Returns True when something was added."""
    changed = False
    if not stop.get("image") and found.get("image"):
        credit = f"{found['author']}, via Wikimedia Commons" if found.get("author") else "Wikimedia Commons"
        stop.update(
            image=found["image"], image_credit=credit, image_license=found["licence"], image_source=found["page"]
        )
        changed = True
    if not stop.get("description") and found.get("description"):
        stop.update(
            description=found["description"], description_source=found["page"], description_license=TEXT_LICENSE
        )
        changed = True
    return changed


def needs(stop: dict) -> bool:
    return stop.get("kind") == "stop" and (not stop.get("image") or not stop.get("description"))


def fill(stops: list[dict], seconds: float = WIKI_SECONDS, find=None) -> int:
    """Fills missing photos and descriptions in place. Returns how many places got something."""
    by_title: dict[str, list[dict]] = {}
    for s in stops:
        if needs(s):
            by_title.setdefault(_title(s), []).append(s)
    by_title.pop("", None)
    if not by_title:
        return 0
    find = find or lookup
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    jobs = {pool.submit(find, t): t for t in by_title}
    done, _ = wait(jobs, timeout=seconds)
    pool.shutdown(wait=False)  # late answers still fill the cache for next time
    filled = 0
    for job in done:
        try:
            found = job.result()
        except Exception:  # offline or a bad answer: the placeholder stays
            continue
        for s in by_title[jobs[job]]:
            filled += apply(s, found)
    return filled


def fill_plans(plans: list[dict], seconds: float = WIKI_SECONDS) -> int:
    stops = [i for p in plans for d in p["plan"]["days"] for i in d["items"]]
    return fill(stops, seconds)
