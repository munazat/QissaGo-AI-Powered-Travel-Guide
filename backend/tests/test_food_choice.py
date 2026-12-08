"""Only places: food left out of the total and no restaurants named. A meal after the last place
is dinner only in the evening; around midday it is lunch, and in the morning there is none."""

import datetime as dt

from app.agents.orchestrator import Orchestrator
from app.schemas.preferences import TripPreferences
from app.services import plan_extras, price_notes

START = dt.date.today() + dt.timedelta(days=30)


def prefs(**kw):
    base = dict(
        city="islamabad",
        days=2,
        start_date=START,
        group_type="friends",
        group_size=3,
        budget=150000,
        interests_answered=True,
    )
    return TripPreferences(**{**base, **kw})


def totals(catalog, **kw):
    return Orchestrator().run(prefs(**kw), catalog)["plans"][0]["plan"]["totals"]


def test_only_places_leaves_food_out_of_the_total(catalog):
    with_food, without = totals(catalog), totals(catalog, include_food=False)
    assert without["not_included"]["meals"] == with_food["meals"] > 0
    parts = ("entries", "transport", "jeep", "stay", "travel_to_city")
    assert without["total"] == sum(without[k] for k in parts if k not in without["not_included"])
    assert without["left"] == without["budget"] - without["total"]
    assert all(row["meals"] == 0 for row in without["per_day"])


def test_prices_note_says_food_is_not_in_the_total(catalog):
    plan = Orchestrator().run(prefs(include_food=False), catalog)["plans"][0]["plan"]
    food = next(n["text"] for n in plan["price_notes"] if n["kind"] == "food")
    assert food.endswith("not in the total.")


class Look:
    failed = False

    def prefetch(self, jobs, seconds=0):
        self.jobs = jobs

    def get(self, fn, city, lat, lon, extra):
        return [{"name": f"Cafe {i}", "lat": lat, "lon": lon, "meal_pp": 700} for i in range(3)]


def _day(end):
    return {
        "items": [
            {"kind": "stop", "name": "Fatima Jinnah Park", "lat": 33.70, "lon": 73.03, "start": "09:16", "end": end}
        ]
    }


def _run(day, **kw):
    p = {"city": {"id": "islamabad", "lat": 33.7, "lon": 73.0}, "days": 1, "needs": [], "size": 3, "city_id": "x"}
    look = Look()
    plan_extras.add_extras([{"plan": {"days": [day], "totals": {"hotel": "mid"}}}], {**p, **kw}, look)
    return look


def test_only_places_names_no_restaurants():
    day = _day("17:30")
    look = _run(day, include_food=False)
    assert day["food"] == [] and not any(i.get("type") in ("lunch", "dinner") for i in day["items"])
    assert look.jobs == []  # no food lookups at all


def test_no_dinner_in_the_morning():
    day = _day("10:31")
    _run(day)
    assert not any(i.get("type") == "dinner" for i in day["items"])


def test_midday_end_gets_lunch_not_dinner():
    day = _day("11:30")
    _run(day)
    meals = [i for i in day["items"] if i.get("type") in ("lunch", "dinner")]
    assert [m["type"] for m in meals] == ["lunch"] and meals[0]["title"].startswith("Lunch at ")


def test_evening_end_gets_dinner():
    day = _day("18:00")
    _run(day)
    assert [i["type"] for i in day["items"] if i.get("type") == "dinner"] == ["dinner"]
    assert price_notes  # module used by the plan notes
