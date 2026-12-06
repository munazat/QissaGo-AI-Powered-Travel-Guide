"""Words for a plan: step-by-step directions per day (code) and a short overview (Ollama).

Distances, times and prices only come from the plan itself. The LLM only sees place
names and must not write numbers; if it does, the plain template is used instead.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, wait

from app.services.llm import LLM

MAX_OVERVIEW = 400
TEXT_SECONDS = 15  # longest wait for the model to write the overviews
PROMPT = (
    "Write a friendly two-sentence overview of this {days}-day trip to {city}. "
    "Mention a few of these places by name: {places}. "
    "Do not write any numbers, prices, times or distances. Plain text only."
)


def duration(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def _how_far(leg: dict | None) -> str:
    return f" ({leg['km']:g} km, {duration(leg['minutes'])})" if leg else ""


def directions(day: dict) -> str:
    """'Start at Gulberg, then Lahore Fort (2.1 km, 8 min), then ..., then back to Gulberg.'"""
    parts = []
    for item in day["items"]:
        kind, leg = item["kind"], item.get("leg")
        if kind == "travel":
            parts.append(f"travel {item['title']}{_how_far(leg)}")
        elif kind == "start":
            parts.append(f"start at {item['title']}")
        elif kind == "stop":
            parts.append(f"{'then ' if parts else 'start at '}{item['name']}{_how_far(leg) if parts else ''}")
        elif kind == "return":
            parts.append(f"then {item['title'][0].lower()}{item['title'][1:]}{_how_far(leg)}")
    text = ", ".join(parts)
    return (text[0].upper() + text[1:] + ".") if text else ""


def template(city: str, days: list[dict]) -> str:
    names = [s["name"] for d in days for s in d["items"] if s["kind"] == "stop"]
    return f"{city}: {', '.join(names[:3])}{' and more' if len(names) > 3 else ''}." if names else city


def overview(city: str, days: list[dict], llm: LLM | None) -> str:
    names = [s["name"] for d in days for s in d["items"] if s["kind"] == "stop"]
    text = None
    if llm is not None and names and hasattr(llm, "write"):
        text = llm.write(PROMPT.format(days=len(days), city=city, places=", ".join(names[:8])))
    if not text or re.search(r"\d", text) or len(text) > MAX_OVERVIEW:
        return template(city, days)  # the model wrote numbers or nothing useful
    return " ".join(text.split())


def add_text(plans: list[dict], city: str, llm: LLM | None, seconds: float = TEXT_SECONDS) -> None:
    """Directions for every day, and an overview per plan. The overviews are written side by side;
    one that takes longer than `seconds` gets the short template instead."""
    for p in plans:
        for d in p["plan"]["days"]:
            d["directions"] = directions(d)
        p["plan"]["overview"] = template(city, p["plan"]["days"])
    pool = ThreadPoolExecutor(max_workers=max(1, len(plans)))
    futures = {pool.submit(overview, city, p["plan"]["days"], llm): p for p in plans}
    done, _ = wait(futures, timeout=seconds)
    pool.shutdown(wait=False)
    for f in done:
        try:
            futures[f]["plan"]["overview"] = f.result()
        except Exception:  # the model failed: keep the template
            pass
