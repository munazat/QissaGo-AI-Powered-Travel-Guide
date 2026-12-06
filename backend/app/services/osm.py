"""OpenStreetMap lookups (free, no key): Overpass for nearby places, Nominatim for addresses.

Every answer is cached on disk. If the APIs fail, an older cached answer is used;
if there is none, OsmUnavailable is raised so callers can show a clear message.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import requests

from app.core.config import get_settings

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache" / "osm"
FRESH_SECONDS = 7 * 24 * 3600
HEADERS = {"User-Agent": "QissaGo/0.1 (student travel planner)"}
OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
NOMINATIM = "https://nominatim.openstreetmap.org/search"
PAKISTAN_BOX = "60.8,37.1,77.9,23.6"  # Nominatim viewbox: west,north,east,south

_lock = threading.Lock()
_last_nominatim = [0.0]


class OsmUnavailable(Exception):
    pass


def _path(key: str) -> Path:
    return CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def _read(key: str) -> tuple[float, list] | None:
    p = _path(key)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d["saved"], d["data"]
    except (ValueError, KeyError):
        return None


def _write(key: str, data: list) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _path(key).write_text(json.dumps({"saved": time.time(), "data": data}), encoding="utf-8")


def cached(key: str, fetch) -> list:
    """Fresh cache -> live fetch -> stale cache -> OsmUnavailable."""
    hit = _read(key)
    if hit and time.time() - hit[0] < FRESH_SECONDS:
        return hit[1]
    if get_settings().live_osm:
        try:
            data = fetch()
            _write(key, data)
            return data
        except (requests.RequestException, ValueError, KeyError):
            pass
    if hit:
        return hit[1]
    raise OsmUnavailable("OpenStreetMap is not reachable right now")


def overpass(query: str) -> list[dict]:
    """Runs an Overpass QL query on the first mirror that answers. Returns its elements."""
    timeout = get_settings().osm_timeout_seconds
    for url in OVERPASS:
        try:
            r = requests.post(url, data={"data": query}, headers=HEADERS, timeout=(4, timeout))
            if r.ok and r.headers.get("content-type", "").startswith("application/json"):
                return r.json()["elements"]
        except (requests.RequestException, ValueError, KeyError):
            continue
    raise requests.ConnectionError("no Overpass mirror answered")


def nominatim(params: dict) -> list[dict]:
    """Nominatim search, at most one request per second (their usage policy)."""
    with _lock:
        wait = 1.0 - (time.monotonic() - _last_nominatim[0])
        if wait > 0:
            time.sleep(wait)
        _last_nominatim[0] = time.monotonic()
    base = {"format": "jsonv2", "countrycodes": "pk", "extratags": 1}
    r = requests.get(NOMINATIM, params={**base, **params}, headers=HEADERS, timeout=get_settings().osm_timeout_seconds)
    r.raise_for_status()
    return r.json()


def box(lat: float, lon: float, radius_m: int) -> str:
    d = radius_m / 111_000
    return f"{lon - d:.5f},{lat + d:.5f},{lon + d:.5f},{lat - d:.5f}"


def geocode(text: str) -> dict | None:
    """Address, hotel or area name -> {name, lat, lon}, searched inside Pakistan."""
    text = " ".join(text.split())
    if not text:
        return None
    rows = cached(f"geo|{text.lower()}", lambda: nominatim({"q": text, "limit": 1, "viewbox": PAKISTAN_BOX}))
    if not rows:
        return None
    r = rows[0]
    return {
        "name": r.get("name") or text,
        "address": r.get("display_name", ""),
        "lat": float(r["lat"]),
        "lon": float(r["lon"]),
    }
