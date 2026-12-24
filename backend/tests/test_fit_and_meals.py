"""A5 drive time in the day, A7 meal-stop city on the road, A8 reasons when fewer places fit,
A13 checks on suggested restaurants."""

import datetime as dt

from app.agents import scheduling
from app.agents.intake.agent import way_city
from app.agents.orchestrator import Orchestrator, same_plans_note
from app.agents.validator import MEAL_MAX_KM, meal_problems, pick_meal
from app.schemas.preferences import TripPreferences
from app.services import plan_extras

START = dt.date.today() + dt.timedelta(days=30)


def prefs(**kw):
    base = dict(
        city="bahawalpur",
        days=1,
        start_date=START,
        group_type="solo",
        group_size=1,
        budget=60000,
        interests_answered=True,
        home_city="islamabad",
        travel_mode="car",
    )
    return TripPreferences(**{**base, **kw})


# ------------------------------------------------------------------ A5 drive time
def test_day_window_leaves_after_the_drive_and_ends_in_time_to_drive_home():
    p = {"day_start": "08:30", "days": 1, "drive_minutes": 450}
    assert scheduling.day_window(p, 0) == (7 * 60 + 450, 23 * 60 - 450)
    assert scheduling.hours_for_places(p) == 1.0


def test_day_window_without_a_drive_is_the_normal_day():
    p = {"day_start": "08:30", "days": 2}
    assert scheduling.day_window(p, 0) == (8 * 60 + 30, scheduling.DAY_LIMIT)
    assert scheduling.day_window(p, 1) == (8 * 60 + 30, scheduling.DAY_LIMIT)


def test_two_day_trip_drives_in_on_day_one_and_home_on_day_two():
    p = {"day_start": "08:30", "days": 2, "drive_minutes": 240}
    assert scheduling.day_window(p, 0)[0] == 7 * 60 + 240
    assert scheduling.day_window(p, 1) == (8 * 60 + 30, 23 * 60 - 240)


# ------------------------------------------------------------------ A7 meal-stop city
def test_islamabad_to_bahawalpur_does_not_stop_in_lahore(catalog):
    way = way_city(catalog, "islamabad", "bahawalpur")
    assert way is None or way["id"] != "lahore"


def test_meal_stop_city_is_on_the_road(catalog):
    from app.services import distances

    way = way_city(catalog, "islamabad", "bahawalpur")
    if way:
        direct = distances.road_km("islamabad", "bahawalpur")
        via = distances.road_km("islamabad", way["id"]) + distances.road_km(way["id"], "bahawalpur")
        assert via <= 1.10 * direct


def test_no_meal_stop_city_between_neighbours(catalog):
    assert way_city(catalog, "islamabad", "rawalpindi") is None


# ------------------------------------------------------------------ A8 reasons
def test_fit_notes_explain_the_drive():
    p = {"day_start": "08:30", "days": 1, "drive_minutes": 450}
    notes = scheduling.fit_notes(p, ["Lal Suhanra National Park"], 0)
    assert notes[0] == "Long drive: about 15.0 hours on the road in one day."
    assert "7.5 hours each way" in notes[1] and "1.0 hours" in notes[1]
    assert "Lal Suhanra National Park" in notes[1]


def test_short_drive_has_no_long_drive_note():
    assert scheduling.fit_notes({"day_start": "08:30", "days": 1, "drive_minutes": 90}, [], 0) == []


def test_fit_notes_explain_the_budget():
    notes = scheduling.fit_notes({"day_start": "08:30", "days": 2}, [], 3)
    assert notes == ["3 more places would go over your budget."]


def test_no_fit_notes_when_everything_fits():
    assert scheduling.fit_notes({"day_start": "08:30", "days": 2}, [], 0) == []


def test_plans_carry_fit_notes(catalog):
    res = Orchestrator().run(prefs(), catalog)
    for pl in res["plans"]:
        assert "fit_notes" in pl["plan"]
    dropped = [pl for pl in res["plans"] if pl["plan"]["dropped"]]
    for pl in dropped:
        assert any("drive" in n for n in pl["plan"]["fit_notes"])


def _plan(ids):
    return {"plan": {"days": [{"items": [{"kind": "stop", "id": i} for i in ids]}]}}


def test_same_plans_are_named():
    assert "Only one set of places" in same_plans_note([_plan(["a"]), _plan(["a"]), _plan(["a"])])
    assert same_plans_note([_plan(["a"]), _plan(["a"]), _plan(["b"])]) == "Two of the plans visit the same places."
    assert same_plans_note([_plan(["a"]), _plan(["b"]), _plan(["c"])]) == ""


# ------------------------------------------------------------------ A13 meal checks
NEAR = {"lat": 31.52, "lon": 74.35, "name": "Lahore Fort"}


def food(name="Cafe", lat=31.53, lon=74.36, meal_pp=800):
    return {"name": name, "lat": lat, "lon": lon, "meal_pp": meal_pp}


def test_good_meal_place_passes():
    assert meal_problems(food(), NEAR) == []


def test_meal_place_far_away_is_rejected():
    far = food(lat=31.52 + (MEAL_MAX_KM + 5) / 111, lon=74.35)
    assert "too far" in meal_problems(far, NEAR)


def test_meal_place_with_bad_fields_is_rejected():
    assert "no name" in meal_problems(food(name=" "), NEAR)
    assert "no location" in meal_problems(food(lat=None), NEAR)
    assert "no location" in meal_problems(food(lat=200), NEAR)
    assert "bad price" in meal_problems(food(meal_pp=-5), NEAR)


def test_repeated_meal_place_is_rejected():
    assert "repeated" in meal_problems(food(), NEAR, {"Cafe"})


def test_pick_meal_skips_bad_ones():
    far = food(name="Far", lat=33.6, lon=73.0)
    assert pick_meal([far, food(name="Used"), food(name="Good")], NEAR, {"Used"})["name"] == "Good"
    assert pick_meal([far], NEAR) is None


class FakeLook:
    failed = False

    def __init__(self, found):
        self.found = found

    def prefetch(self, jobs, seconds=0):
        pass

    def get(self, fn, city, lat, lon, extra):
        return list(self.found)


def test_far_restaurants_never_reach_the_plan():
    day = {
        "items": [
            {"kind": "stop", "name": "Lahore Fort", "lat": 31.52, "lon": 74.35, "start": "09:00", "end": "11:00"},
            {"kind": "break", "type": "lunch", "title": "Lunch", "start": "11:00", "end": "12:00"},
            {"kind": "stop", "name": "Museum", "lat": 31.56, "lon": 74.31, "start": "12:00", "end": "14:00"},
        ]
    }
    plans = [{"plan": {"days": [day], "totals": {"hotel": 0}}}]
    p = {"city": {"id": "lahore", "lat": 31.5, "lon": 74.3}, "days": 1, "needs": [], "size": 2, "city_id": "lahore"}
    far = food(name="Far", lat=33.6, lon=73.0)
    plan_extras.add_extras(plans, p, FakeLook([far, food(name="Near")]))
    assert [f["name"] for f in day["food"]] == ["Near"]
    lunch = next(i for i in day["items"] if i.get("type") == "lunch")
    assert lunch["place"]["name"] == "Near"
    dinner = [i for i in day["items"] if i.get("type") == "dinner"]
    assert not dinner  # the only near place is already lunch


def test_viable_options_keeps_the_cheapest_of_equivalent_sightseeing_routes():
    from app.agents.orchestrator import viable_options

    options = []
    examples = [
        ("balanced", "mid", 2500, 95, ["a", "b"]),
        ("deepdive", "mid", 2500, 87, ["b", "a"]),
        ("saver", "budget", 2200, 80, ["a", "b"]),
    ]
    for variant, tier, total, score, ids in examples:
        option = _plan(ids)
        option.update(variant=variant, match_score=score)
        option["plan"]["totals"] = {"hotel": tier, "within": True, "total": total}
        options.append(option)
    assert [option["variant"] for option in viable_options(options, 3000)] == ["saver"]
    alternate = _plan(["a", "c"])
    alternate.update(variant="deepdive", match_score=90)
    alternate["plan"]["totals"] = {"hotel": "budget", "within": True, "total": 2200}
    assert [option["variant"] for option in viable_options([*options, alternate], 3000)] == ["deepdive", "saver"]


def _spot(name, lat, minutes, best="morning"):
    return {
        "id": name,
        "name": name,
        "lat": lat,
        "lon": 74.0,
        "open": "08:00",
        "close": "19:00",
        "minutes": minutes,
        "best_time": best,
        "outdoor": True,
        "cost_pp": 0,
    }


DRY = {"hot": False, "rainy": False}


def test_a_long_visit_over_lunchtime_gets_lunch_first():
    from app.agents.scheduling import layout_day

    items, _ = layout_day([_spot("A", 31.50, 150), _spot("B", 31.52, 150)], DRY, "09:30", 20, 1)
    kinds = [(i["kind"], i["start"]) for i in items]
    assert ("break", "12:00") in kinds
    lunch = next(i for i in items if i["kind"] == "break")
    second = [i for i in items if i["kind"] == "stop"][1]
    assert lunch["end"] <= second["start"]


def test_a_day_ending_at_lunchtime_ends_with_lunch():
    from app.agents.scheduling import layout_day

    items, _ = layout_day([_spot("A", 31.50, 60), _spot("B", 31.501, 90)], DRY, "10:00", 20, 1)
    assert [i["kind"] for i in items] == ["stop", "stop", "break"] and items[-1]["title"] == "Lunch"
    morning, _ = layout_day([_spot("A", 31.50, 60)], DRY, "09:00", 20, 1)
    assert all(i["kind"] == "stop" for i in morning)  # done by 10:00: no lunch to plan


def test_a_city_that_runs_out_of_places_says_so():
    from app.agents.orchestrator import thin_days_note

    def day(n, minutes, travel=False):
        items = [{"kind": "stop", "minutes": m} for m in minutes]
        return {"day": n, "items": items + ([{"kind": "travel"}] if travel else [])}

    days = [day(1, [120, 90]), day(2, [150, 60]), day(3, [60]), day(4, [45])]
    note = thin_days_note(days, "Swat")
    assert "about 2 full days" in note and "days 3, 4" in note
    assert thin_days_note([day(1, [60], True), day(2, [180]), day(3, [45], True)], "Hunza") == ""
