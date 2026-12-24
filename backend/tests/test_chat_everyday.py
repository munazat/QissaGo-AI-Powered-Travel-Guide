"""Everyday ways of answering the trip chat that used to stall it or lose details."""

import datetime as dt

import pytest

from app.agents.intake.conversation import handle_turn
from app.schemas.preferences import TripPreferences
from app.services.llm import NoLLM

TODAY = dt.date(2026, 12, 24)


def talk(catalog, *texts):
    prefs, awaiting, turn = TripPreferences(), "city", None
    for text in texts:
        turn = handle_turn(prefs, awaiting, catalog, TODAY, NoLLM(), text=text)
        prefs, awaiting = turn.preferences, turn.awaiting
    return turn


def test_a_lone_number_is_asked_about_not_refused(catalog):
    turn = talk(catalog, "karachi", "3 days", "6")
    assert "Sorry" not in turn.reply and "6 the number of people" in turn.reply
    assert turn.suggestions[0] == "6 people"
    assert talk(catalog, "karachi", "3 days", "6", "6 people").preferences.group_size == 6


def test_too_many_days_says_so_and_dates_show_the_year(catalog):
    turn = talk(catalog, "swat for 12 days starting 1 december")
    assert turn.preferences.days == 7 and "most I can plan" in turn.reply
    assert turn.preferences.start_date == dt.date(2027, 12, 1) and "2027" in turn.reply


@pytest.mark.parametrize(
    "text,start,days",
    [
        ("lahore from 31/12 to 2/1", dt.date(2026, 12, 31), 3),
        ("lahore 28 dec - 3 jan", dt.date(2026, 12, 28), 7),
        ("lahore dec 30 till jan 1", dt.date(2026, 12, 30), 3),
        ("lahore 20-22 jan", dt.date(2027, 1, 20), 3),
        ("murree next month for 3 days", dt.date(2027, 1, 1), 3),
    ],
)
def test_date_ranges(catalog, text, start, days):
    prefs = talk(catalog, text).preferences
    assert (prefs.start_date, prefs.days) == (start, days)


@pytest.mark.parametrize("text", ["akela", "akeli", "main akela ja raha hun"])
def test_alone_in_roman_urdu(catalog, text):
    prefs = talk(catalog, "hunza", text).preferences
    assert (prefs.group_type, prefs.group_size) == ("solo", 1)


def test_multi_city_keeps_the_total_days(catalog):
    turn = talk(catalog, "5 day trip to Lahore and Islamabad for 2 people", "already there")
    assert turn.reply.startswith("Of the 5 days, how many in Lahore?")
    too_many = talk(catalog, "5 day trip to Lahore and Islamabad", "already there", "5 days")
    assert "at most 4" in too_many.reply and too_many.awaiting == "multi_days"
    done = talk(catalog, "5 day trip to Lahore and Islamabad for 2 people", "already there", "2 days")
    assert [(c.city, c.days) for c in done.preferences.multi] == [("lahore", 2), ("islamabad", 3)]
    assert "Islamabad gets the other 3 days" in done.reply


def test_known_group_size_is_not_asked_as_solo(catalog):
    turn = talk(catalog, "lahore for 2 people", "already there", "3 days", "tomorrow")
    assert turn.awaiting == "group_type" and "Solo" not in turn.suggestions
    assert "2 of you" in turn.reply


def test_other_details_answer_the_more_cities_question(catalog):
    turn = talk(catalog, "lahore", "already there", "3 days")
    assert turn.preferences.days == 3 and turn.preferences.more_answered
    assert "couldn't add that city" not in turn.reply


def test_budget_minimum_waits_for_the_group(catalog):
    turn = talk(catalog, "lahore", "already there", "only lahore", "2 days", "tomorrow", "budget 15k")
    assert turn.preferences.budget == 15000
    assert "minimum" not in turn.reply


@pytest.mark.parametrize(
    "texts,total,each",
    [
        (["karachi, 50,000 per person, 4 of us, 3 days"], 200_000, 50_000),
        (["peshawar 3 din 40 hazaar har banda 2 log"], 80_000, 40_000),
        (["lahore 3 days 30k each", "friends", "5 people"], 150_000, 30_000),  # group told later
        (["lahore 3 days budget 40000 for 2 people"], 40_000, None),
    ],
)
def test_a_budget_per_person_becomes_the_group_total(catalog, texts, total, each):
    turn = talk(catalog, *texts)
    assert turn.preferences.budget == total and turn.preferences.budget_each == each


def test_a_per_person_budget_is_said_back_as_such(catalog):
    assert "Rs 30,000 per person" in talk(catalog, "lahore 3 days 30k each").reply
    assert "Rs 200,000 (Rs 50,000 each)" in talk(catalog, "karachi 50k per person, 4 of us").reply


@pytest.mark.parametrize(
    "answer,city,home",
    [
        ("actually make it karachi", "karachi", None),
        ("go to murree instead", "murree", None),
        ("lahore nahi balke murree", "murree", None),
        ("karachi", "lahore", "karachi"),
        ("i am coming from karachi", "lahore", "karachi"),
    ],
)
def test_changing_the_destination_at_the_start_question(catalog, answer, city, home):
    prefs = talk(catalog, "lahore 2 days", answer).preferences
    assert prefs.city == city and prefs.home_city == home and not prefs.multi


def test_days_after_several_cities_are_the_whole_trip(catalog):
    turn = talk(catalog, "lahore islamabad murree 6 days")
    assert [c.days for c in turn.preferences.multi] == [None, None, None]
    assert turn.preferences.multi_total == 6 and "6 days in total" in turn.reply
    turn = talk(catalog, "lahore islamabad murree 6 days", "already there", "2", "2")
    assert [c.days for c in turn.preferences.multi] == [2, 2, 2] and turn.preferences.days == 6


def test_per_city_days_leave_no_stale_total(catalog):
    turn = talk(catalog, "3 days in lahore and 2 in islamabad")
    assert turn.preferences.days == 5 and turn.preferences.multi_total is None
    assert "Lahore (3 days) and Islamabad (2 days)" in turn.reply


def test_too_few_days_for_the_cities_is_said(catalog):
    turn = talk(catalog, "lahore islamabad murree 2 days")
    assert "too few for 3 cities" in turn.reply and turn.preferences.multi_total is None
