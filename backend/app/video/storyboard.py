"""From a plan and a template to the scenes of a travel video (FR-V1, FR-V2).

No drawing happens here: this decides which stops go in, in what order, for how long,
and what each caption says. Captions come only from the stop's own data (name, time,
category) and the first sentence of its stored source description, the same text the
narration is written from, so a video never says something the sources do not.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.core.config import BACKEND_DIR
from app.narration.grounding import split_sentences

TEMPLATES_FILE = BACKEND_DIR / "data" / "video" / "templates.json"
CREDITS_PER_CARD = 7
LINE_LIMIT = 150  # characters of the source sentence shown under a stop


@dataclass
class Template:
    id: str
    name: str
    description: str
    pacing: dict
    style: dict

    @property
    def portrait(self) -> bool:
        return self.style["height"] > self.style["width"]


@dataclass
class Scene:
    kind: str  # title | day | stop | credits
    seconds: float
    heading: str
    line: str = ""
    label: str = ""  # small text above the heading, e.g. "DAY 2"
    image: Path | None = None
    backdrop: bool = False  # True: the image is only a soft background (no photo of this place)
    credit: str = ""
    poi_id: str | None = None
    day: int | None = None
    lines: list[str] = field(default_factory=list)  # the credits card


@lru_cache(maxsize=1)
def load_templates() -> dict[str, Template]:
    data = json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
    return {t["id"]: Template(**t) for t in data["templates"]}


def stop_line(stop: dict) -> str:
    """First sentence of the stop's source description, or nothing when it is too long or missing."""
    text = re.sub(r"\s*\([^)]*\)", "", stop.get("description") or "")  # "(Urdu: ...)" asides
    sentences = split_sentences(text)
    if not sentences:
        return ""
    first = sentences[0].strip()
    if len(first) <= LINE_LIMIT:
        return first
    cut = first[:LINE_LIMIT].rsplit(", ", 1)[0]  # end at a clause when one is near (not inside "3,312")
    return cut + "…" if len(cut) > 60 else ""


def _category(stop: dict) -> str:
    return (stop.get("category") or "").strip().capitalize()


def plan_stops(plan: dict) -> list[tuple[int, dict]]:
    seen, out = set(), []
    for day in plan.get("days", []):
        for item in day.get("items", []):
            if item.get("kind") == "stop" and item.get("id") not in seen:
                seen.add(item.get("id"))
                out.append((day.get("day", 0), item))
    return out


def pick(stops: list[tuple[int, dict]], how: str, limit: int) -> list[tuple[int, dict]]:
    """ "best": the must-see stops first, preferring ones with a photo, then back in trip order."""
    if how == "all" or len(stops) <= limit:
        return stops[:limit]

    def worth(i: int) -> tuple[float, int]:  # a stop with a photo counts for more in a short reel
        stop = stops[i][1]
        return -(int(stop.get("priority") or 1) + (1.5 if stop.get("image") else 0)), i

    ranked = sorted(range(len(stops)), key=worth)
    return [stops[i] for i in sorted(ranked[:limit])]


def _caption(t: Template, day: int, stop: dict, multi_day: bool) -> tuple[str, str]:
    label = f"DAY {day}" if multi_day else ""
    kind = t.style["caption"]
    if kind == "time_name":
        when = f"{stop['start']} – {stop['end']}" if stop.get("start") and stop.get("end") else ""
        return label, " · ".join(x for x in (when, _category(stop)) if x)
    if kind == "name_line":
        return label, stop_line(stop) or _category(stop)
    return label, _category(stop)


def _credit(stop: dict) -> str:
    who = (stop.get("image_credit") or "").strip()
    licence = (stop.get("image_license") or "").strip()
    if not who and not licence:
        return ""
    return "Photo: " + ", ".join(x for x in (who, licence) if x)


def build(
    t: Template,
    *,
    title: str,
    cities: list[str],
    start: dt.date,
    days: int,
    plan: dict,
    photo,  # (stop) -> Path | None, a local copy of the stop's own photo
    city_photo,  # (city_id) -> (Path | None, credit)
    city_names: dict[str, str] | None = None,
) -> list[Scene]:
    p = t.pacing
    stops = pick(plan_stops(plan), p.get("pick", "all"), int(p["max_stops"]))
    if not stops:
        raise ValueError("This plan has no places to put in a video yet.")
    first_city = stops[0][1].get("city_id") or ""
    cover, cover_credit = city_photo(first_city)
    end = start + dt.timedelta(days=max(days, 1) - 1)
    when = f"{start:%d %b}" if days <= 1 else f"{start:%d %b} – {end:%d %b %Y}"
    scenes = [
        Scene(
            "title",
            p["title_seconds"],
            " & ".join(cities) or title,
            f"{days} {'day' if days == 1 else 'days'} · {when}",
            label=title.upper(),
            image=cover,
            backdrop=True,
        )
    ]
    multi_day = days > 1
    credits: dict[str, str] = {}
    if cover and cover_credit:
        credits[f"city:{first_city}"] = cover_credit
    current_day = None
    for day, stop in stops:
        if p.get("day_seconds") and day != current_day:
            date = start + dt.timedelta(days=day - 1)
            count = sum(1 for d, _ in stops if d == day)
            scenes.append(
                Scene(
                    "day",
                    p["day_seconds"],
                    f"Day {day}",
                    f"{date:%A %d %B} · {count} {'stop' if count == 1 else 'stops'}",
                    day=day,
                )
            )
        current_day = day
        own = photo(stop)
        image, backdrop, credit = own, False, _credit(stop) if own else ""
        if not own:
            image, city_credit = city_photo(stop.get("city_id") or first_city)
            backdrop = True
            credit = ""
            if image and city_credit:
                credits.setdefault(f"city:{stop.get('city_id') or first_city}", city_credit)
        elif credit:
            credits[stop["name"]] = credit
        label, line = _caption(t, day, stop, multi_day)
        scenes.append(
            Scene(
                "stop",
                p["stop_seconds"],
                stop["name"],
                line,
                label=label,
                image=image,
                backdrop=backdrop,
                credit=credit,
                poi_id=stop.get("id"),
                day=day,
            )
        )
    city_names = city_names or {}
    lines = [
        f"{city_names.get(key[5:], key[5:].capitalize()) + ' (backgrounds)' if key.startswith('city:') else key}: "
        f"{who.removeprefix('Photo: ')}"
        for key, who in credits.items()
    ]
    pages = [lines[i : i + CREDITS_PER_CARD] for i in range(0, len(lines), CREDITS_PER_CARD)] or [[]]
    for n, page in enumerate(pages):
        heading = "Made with QissaGo" if n == len(pages) - 1 else "Photo credits"
        scenes.append(
            Scene("credits", p["end_seconds"], heading, "Photos from Wikimedia Commons" if page else "", lines=page)
        )
    return scenes


def timeline(scenes: list[Scene]) -> list[tuple[Scene, float, float]]:
    """Each scene with its start and end second in the finished video."""
    out, t = [], 0.0
    for s in scenes:
        out.append((s, round(t, 2), round(t + s.seconds, 2)))
        t += s.seconds
    return out


def duration(scenes: list[Scene]) -> float:
    return round(sum(s.seconds for s in scenes), 2)
