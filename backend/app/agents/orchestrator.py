"""Orchestrator agent: runs the specialist agents in order, then scores and ranks
the three finished plans (match score out of 100)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import TypeVar

from app.schemas.preferences import TripPreferences
from app.services import price_notes
from app.services.catalog import Catalog

from .base import Agent
from .budget import HOTEL_LABELS, BudgetAgent, fixed_spend
from .destination import VARIANTS, DestinationAgent
from .enrichment import EnrichmentAgent
from .intake.agent import IntakeAgent
from .scheduling import SchedulingAgent, fit_notes
from .validator import ValidatorAgent
from .weather import WeatherAgent

PIPELINE = (IntakeAgent, WeatherAgent, DestinationAgent, BudgetAgent, SchedulingAgent, ValidatorAgent, EnrichmentAgent)


def plan_stats(days: list[dict], prefs: dict, totals: dict, all_pois: list[dict]) -> tuple[dict, int]:
    """Stats shown on each plan + the match score (0-100)."""
    stops = [s for d in days for s in d["items"] if s["kind"] == "stop"]
    interests = prefs["interests"]
    covered = [i for i in interests if any(i in s["tags"] for s in stops)]
    coverage = 1.0 if not interests else len(covered) / len(interests)
    matching = (sum(1 for s in stops if set(s["tags"]) & set(interests)) / len(stops)) if (stops and interests) else 1.0
    interest_part = 0.5 * coverage + 0.5 * matching

    over = max(0, -totals["left"]) / max(1, totals["budget"])
    budget_fit = 1.0 if totals["within"] else max(0.0, 1 - over * 3)

    outdoor = [s for s in stops if s["outdoor"]]
    bad = [s for s in outdoor if s.get("weather_note", "").startswith("Rain")]
    weather_fit = 1.0 if not outdoor else 1 - len(bad) / len(outdoor)

    legs = [s["leg"]["km"] for s in stops if s.get("leg")]
    avg_km = sum(legs) / len(legs) if legs else 0
    travel_fit = max(0.0, min(1.0, (15 - avg_km) / 12))

    must = [p for p in all_pois if p["priority"] == 3]
    must_fit = (sum(1 for s in stops if s["priority"] == 3) / min(len(must), len(stops))) if (must and stops) else 1.0
    must_fit = min(1.0, must_fit)

    target = prefs["days"] * prefs["stops_per_day"]
    fullness = min(1.0, len(stops) / target) if target else 1.0

    score = round(
        35 * interest_part + 20 * budget_fit + 15 * fullness + 10 * weather_fit + 10 * travel_fit + 10 * must_fit
    )
    stats = {
        "stops": len(stops),
        "km": round(sum(legs), 1),
        "interest_coverage": round(coverage * 100),
        "covered": covered,
        "weather_fit": round(weather_fit * 100),
        "must_see": sum(1 for s in stops if s["priority"] == 3),
    }
    return stats, score


T = TypeVar("T")


def sightseeing_key(plan: dict) -> frozenset[str]:
    return frozenset(
        stop.get("id") or stop.get("name", "").strip().casefold()
        for day in plan.get("days", [])
        for stop in day.get("items", [])
        if stop.get("kind") == "stop"
    )


def distinct_routes(options: Iterable[T], get_plan: Callable[[T], dict]) -> list[T]:
    """Keep the first candidate in each group that has the same sightseeing stops."""
    routes = {}
    for option in options:
        routes.setdefault(sightseeing_key(get_plan(option)), option)
    return list(routes.values())


def thin_days_note(days: list[dict], city_name: str) -> str:
    """Say so when the city runs out of places and several days hold only a short visit."""
    if len(days) < 3:
        return ""
    short = [
        day["day"]
        for day in days
        if not any(i.get("kind") == "travel" for i in day["items"])  # a driving day is short anyway
        and sum(i.get("minutes", 0) for i in day["items"] if i.get("kind") == "stop") < 120
    ]
    if len(short) < 2:
        return ""
    full = len(days) - len(short)
    return (
        f"{city_name} has only enough places for about {max(full, 1)} full "
        f"{'day' if max(full, 1) == 1 else 'days'}, so days {', '.join(map(str, short))} are short. "
        "A shorter trip, or adding a nearby city, would make better use of your time."
    )


def option_label(index: int, variant: str) -> str:
    if index == 0:
        return "Best match"
    return next((option["label"] for option in VARIANTS if option["id"] == variant), "")


def same_plans_note(plans: list[dict]) -> str:
    """When the plans visit the same places, say so instead of showing three copies as choices."""
    kinds = {sightseeing_key(plan["plan"]) for plan in plans}
    if len(kinds) == 1:
        return "Only one set of places fits this trip, so the plans differ only in hotel and pace."
    if len(kinds) < len(plans):
        return "Two of the plans visit the same places."
    return ""


def viable_options(plans: list[dict], budget: int) -> list[dict]:
    """Keep the least expensive affordable candidate for each set of sightseeing stops."""
    affordable = [plan for plan in plans if plan["plan"]["totals"]["within"]]
    if not affordable:
        cheapest = min(plan["plan"]["totals"]["total"] for plan in plans)
        raise ValueError(
            f"The lowest available estimate is Rs {cheapest:,} for a budget of Rs {budget:,}. "
            "A shorter trip or a higher budget would help."
        )
    affordable.sort(key=lambda option: option["plan"]["totals"]["total"])
    options = distinct_routes(affordable, lambda option: option["plan"])
    options.sort(key=lambda option: -option["match_score"])
    for index, plan in enumerate(options):
        plan["label"] = option_label(index, plan["variant"])
        plan["plan"].pop("plans_note", None)
    return options


OVER_BUDGET_LIMIT = 1.25  # a plan up to this much over the budget is shown, with the amount
TIER_NAMES = {"budget": "budget", "mid": "mid-range", "luxury": "luxury"}


def plan_for_budget(prefs: TripPreferences, build, minimum: int) -> dict:
    """Run build(prefs), trying cheaper hotels when the asked one does not fit. A budget the chat
    accepts (at least `minimum`) or one close to the cost always gets a plan, saying how far over
    it is; only a far smaller budget fails."""
    wanted = prefs.hotel_tier
    tiers = [wanted]
    if wanted in ("mid", "luxury") and "no_stay" not in prefs.needs and prefs.budget_scope != "places_food":
        order = list(TIER_NAMES)
        tiers += reversed(order[: order.index(wanted)])
    for tier in tiers:
        result = build(prefs.model_copy(update={"hotel_tier": tier}))
        if any(p["plan"]["totals"]["within"] for p in result["plans"]):
            result["plans"] = viable_options(result["plans"], prefs.budget)
            if tier != wanted:
                _add_note(
                    result["plans"],
                    f"A {TIER_NAMES[wanted]} hotel does not fit Rs {prefs.budget:,}, "
                    f"so a {TIER_NAMES[tier]} hotel is used.",
                )
            return result
    closest = min(result["plans"], key=lambda p: p["plan"]["totals"]["total"])
    total = closest["plan"]["totals"]["total"]
    if prefs.budget < minimum and total > prefs.budget * OVER_BUDGET_LIMIT:
        viable_options(result["plans"], prefs.budget)  # raises, naming the lowest estimate
    closest["label"] = option_label(0, closest["variant"])
    closest["plan"].pop("plans_note", None)
    _add_note(
        [closest],
        f"The cheapest version of this trip is about Rs {total:,}, Rs {total - prefs.budget:,} over your budget.",
    )
    result["plans"] = [closest]
    return result


def _add_note(plans: list[dict], note: str) -> None:
    for p in plans:
        p["plan"]["fit_notes"] = [note, *p["plan"].get("fit_notes", [])]


class Orchestrator:
    name = "Orchestrator Agent"

    def run(self, prefs: TripPreferences, catalog: Catalog, *, transfer_minutes: tuple[int, int] | None = None) -> dict:
        t0 = time.perf_counter()
        state: dict = {"request": prefs, "catalog": catalog, "trace": [], "transfer_minutes": transfer_minutes}
        agent: Agent
        for agent_cls in PIPELINE:
            agent = agent_cls()
            agent(state)

        p = state["prefs"]
        plans = []
        for v in VARIANTS:
            sch = state["schedules"][v["id"]]
            stats, score = plan_stats(sch["days"], p, sch["totals"], catalog.pois(p["city_id"]))
            first_img = next(
                (s["image"] for d in sch["days"] for s in d["items"] if s["kind"] == "stop" and s.get("image")),
                p["city"]["image"],
            )
            plans.append(
                {
                    "variant": v["id"],
                    "title": v["title"],
                    "label": v["label"],
                    "match_score": score,
                    "image": first_img or "",
                    "plan": {
                        "days": sch["days"],
                        "totals": sch["totals"],
                        "stats": stats,
                        "dropped": sch["dropped"],
                        "weather_source": state["weather"]["source"],
                    },
                }
            )
        for plan in plans:
            plan["plan"]["price_notes"] = price_notes.notes(plan["plan"], p["city"])
            sch = state["schedules"][plan["variant"]]
            plan["plan"]["fit_notes"] = fit_notes(p, sch["dropped"], sch.get("over_budget", 0))
            if thin := thin_days_note(plan["plan"]["days"], p["city"]["name"]):
                plan["plan"]["fit_notes"].append(thin)
            if (requested := p.get("hotel_tier")) and requested != sch["hotel"]:
                base = fixed_spend(p, requested)
                actual = HOTEL_LABELS[sch["hotel"]]
                plan["plan"]["fit_notes"].insert(
                    0,
                    f"This option uses a {actual} hotel. With a {HOTEL_LABELS[requested]} hotel, "
                    f"included fixed costs are Rs {base:,} before sightseeing.",
                )
        note = same_plans_note(plans)
        plans.sort(key=lambda x: -x["match_score"])
        plans[0]["label"] = "Best match"
        state["trace"].append(
            {
                "agent": self.name,
                "role": "Coordinates the agents and ranks the plans",
                "ms": round((time.perf_counter() - t0) * 1000),
                "message": f"Ranked 3 plans. Best: {plans[0]['title']} ({plans[0]['match_score']}/100).",
            }
        )
        out = {"prefs": p, "plans": plans, "trace": state["trace"], "weather_source": state["weather"]["source"]}
        if note:
            out["note"] = note
            for plan in plans:  # kept with each saved plan
                plan["plan"]["plans_note"] = note
        return out
