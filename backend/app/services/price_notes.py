"""The "Prices" note shown under each plan and in the PDF: where each price comes from and how old it is.

Fuel and entry fees have a checked date. Hotel and food prices are estimates and are shown with "~".
"""

from __future__ import annotations

from app.agents import costs

ESTIMATES = "Hotel and food prices are estimates."


def _dates(stops: list[dict]) -> str:
    paid = [s for s in stops if s.get("cost_pp", 0) > 0]
    if not paid:
        return "Entry fees: the places in this plan are free."
    dates = sorted({s["checked_on"] for s in paid if s.get("checked_on")})
    if not dates:
        return "Entry fees: check date not recorded."
    when = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
    missing = " (not recorded for some places)" if any(not s.get("checked_on") for s in paid) else ""
    return f"Entry fees: checked on {when}{missing}."


def _fuel(f: dict) -> str:
    date = f"price checked on {f['checked_on']}" if f["checked_on"] else costs.NO_PRICE_DATE
    text = f"Fuel: {f['type']}, Rs {f['per_litre']:,.2f} per litre at {f['km_per_litre']:g} km per litre, {date}"
    if f.get("note"):
        text += f" ({f['note']})"
    if not f.get("counted", True):
        text += ", not in the total"
    return text + "."


def notes(plan: dict, city: dict) -> list[dict]:
    """Lines for the "Prices" note: [{"kind": "fuel" | "entry" | "hotel" | "food" | "estimate", "text"}]."""
    t = plan["totals"]
    stops = [i for d in plan["days"] for i in d["items"] if i["kind"] == "stop"]
    out = []
    if t.get("fuel"):
        out.append({"kind": "fuel", "text": _fuel(t["fuel"])})
    out.append({"kind": "entry", "text": _dates(stops)})
    if t.get("stay"):
        rate = costs.hotel_rate(city, t.get("hotel") or "budget")
        out.append({"kind": "hotel", "text": f"Hotels: ~Rs {rate:,} a night."})
    left_out = ", not in the total" if "meals" in t.get("not_included", {}) else ""
    out.append({"kind": "food", "text": f"Food: ~Rs {city['meal_pp_day']:,} per person a day{left_out}."})
    out.append({"kind": "estimate", "text": ESTIMATES})
    return out
