"""Where a video gets its pictures: the stop's own photo, else a soft photo of its city.

Photos are the ones the plan already shows, with their author and licence. A photo that
the plan links on Wikimedia is downloaded once into the cache; nothing else is fetched.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from urllib.parse import urlparse

import requests
from PIL import Image

from app.core.config import BACKEND_DIR

STATIC = BACKEND_DIR / "static"
CACHE = BACKEND_DIR / "data" / "cache" / "video_media"
ALLOWED_HOSTS = {"upload.wikimedia.org"}
MAX_BYTES = 8 * 1024 * 1024


def local(url: str) -> Path | None:
    """'/static/images/pois/x.jpg' -> the file, only inside the static folder."""
    if not url.startswith("/static/"):
        return None
    path = (STATIC / url.removeprefix("/static/")).resolve()
    if STATIC.resolve() not in path.parents or not path.is_file():
        return None
    return path


def fetch(url: str, timeout: float = 8.0) -> Path | None:
    """A Wikimedia photo the plan links to, kept in the cache after the first download."""
    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        return None
    suffix = Path(parts.path).suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
        return None
    path = CACHE / (hashlib.sha1(url.encode()).hexdigest()[:20] + suffix)
    if path.is_file():
        return path
    try:
        with requests.get(
            url,
            timeout=timeout,
            stream=True,
            allow_redirects=False,
            headers={"User-Agent": "QissaGo/1.0 (student project)"},
        ) as r:
            if r.status_code != 200:
                return None
            data = b""
            for chunk in r.iter_content(64 * 1024):
                data += chunk
                if len(data) > MAX_BYTES:
                    return None
    except requests.RequestException:
        return None
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()  # an error page or a broken download is not kept
    except (OSError, ValueError):
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def stop_photo(stop: dict) -> Path | None:
    url = (stop.get("image") or "").strip()
    return local(url) or (fetch(url) if url.startswith("https://") else None)


def city_photo(cities: dict[str, dict], city_id: str) -> tuple[Path | None, str]:
    city = cities.get(city_id) or {}
    return local(city.get("image") or ""), (city.get("image_credit") or "").strip()
