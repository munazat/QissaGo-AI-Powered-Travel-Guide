"""OpenStreetMap hotels, food and geocoding: fallbacks, cache, estimates. No internet needed."""

import pytest
import requests

from app.core.config import get_settings
from app.services import nearby, osm

LAHORE = {"id": "lahore", "hotel_budget": 6000, "hotel_mid": 14000, "meal_pp_day": 1800}
HOTELS = [
    {"type": "node", "lat": 31.552, "lon": 74.338, "tags": {"tourism": "hotel", "name": "Pearl Hotel", "stars": "5"}},
    {"type": "node", "lat": 31.560, "lon": 74.322, "tags": {"tourism": "hotel", "name": "Indus Hotel"}},
    {"type": "way", "center": {"lat": 31.548, "lon": 74.344}, "tags": {"tourism": "guest_house", "name": "Mall Inn"}},
    {"type": "node", "lat": 31.55, "lon": 74.34, "tags": {"tourism": "hotel"}},  # no name: skipped
]
FOOD = [
    {
        "lat": 31.551,
        "lon": 74.341,
        "tags": {"amenity": "restaurant", "name": "Tikka House", "cuisine": "regional;kebab"},
    },
    {"lat": 31.552, "lon": 74.342, "tags": {"amenity": "fast_food", "name": "Burger Point", "cuisine": "burger"}},
    {"lat": 31.553, "lon": 74.343, "tags": {"amenity": "cafe", "name": "Green Cafe", "diet:vegetarian": "yes"}},
]


class Resp:
    def __init__(self, data, ok=True, ctype="application/json"):
        self.data, self.ok, self.headers = data, ok, {"content-type": ctype}

    def json(self):
        return self.data

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError("bad")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(osm, "CACHE_DIR", tmp_path / "osm")
    monkeypatch.setattr(get_settings(), "live_osm", True)
    osm._last_nominatim[0] = -10.0


def overpass_returns(monkeypatch, elements):
    monkeypatch.setattr(osm.requests, "post", lambda *a, **k: Resp({"elements": elements}))


def offline(monkeypatch):
    def fail(*a, **k):
        raise requests.Timeout("timed out")

    monkeypatch.setattr(osm.requests, "post", fail)
    monkeypatch.setattr(osm.requests, "get", fail)


def test_hotels_nearest_first_with_estimates(monkeypatch):
    overpass_returns(monkeypatch, HOTELS)
    out = nearby.hotels(LAHORE, 31.5497, 74.3436)
    assert [h["name"] for h in out] == ["Mall Inn", "Pearl Hotel", "Indus Hotel"]
    assert all(h["estimated"] for h in out)
    assert out[0]["km"] <= out[1]["km"] <= out[2]["km"]
    by_name = {h["name"]: h for h in out}
    assert by_name["Pearl Hotel"]["tier"] == "luxury"
    assert by_name["Pearl Hotel"]["price_per_night"] == 35000
    assert by_name["Indus Hotel"]["price_per_night"] == 14000
    assert by_name["Mall Inn"]["price_per_night"] == 6000


@pytest.mark.parametrize(
    "tier,names", [("budget", ["Mall Inn"]), ("mid", ["Indus Hotel"]), ("luxury", ["Pearl Hotel"])]
)
def test_hotel_tier_filter(monkeypatch, tier, names):
    overpass_returns(monkeypatch, HOTELS)
    assert [h["name"] for h in nearby.hotels(LAHORE, 31.5497, 74.3436, tier)] == names


def test_no_hotels_found(monkeypatch):
    overpass_returns(monkeypatch, [])
    monkeypatch.setattr(osm.requests, "get", lambda *a, **k: Resp([]))
    assert nearby.hotels(LAHORE, 31.5, 74.3) == []


def test_overpass_down_uses_nominatim(monkeypatch):
    monkeypatch.setattr(osm.requests, "post", lambda *a, **k: Resp("<html>error</html>", ctype="text/html"))
    rows = [{"name": "Lahore Hotel", "lat": "31.57", "lon": "74.32", "type": "hotel", "extratags": {"stars": "3"}}]
    monkeypatch.setattr(osm.requests, "get", lambda *a, **k: Resp(rows))
    out = nearby.hotels(LAHORE, 31.5497, 74.3436)
    assert out[0]["name"] == "Lahore Hotel" and out[0]["tier"] == "mid"


def test_offline_without_cache_raises(monkeypatch):
    offline(monkeypatch)
    with pytest.raises(osm.OsmUnavailable):
        nearby.hotels(LAHORE, 31.5, 74.3)


def test_offline_uses_stale_cache(monkeypatch):
    overpass_returns(monkeypatch, HOTELS)
    first = nearby.hotels(LAHORE, 31.5497, 74.3436)
    monkeypatch.setattr(osm, "FRESH_SECONDS", -1)  # everything counts as old
    offline(monkeypatch)
    assert nearby.hotels(LAHORE, 31.5497, 74.3436) == first


def test_fresh_cache_skips_network(monkeypatch):
    overpass_returns(monkeypatch, HOTELS)
    nearby.hotels(LAHORE, 31.5497, 74.3436)
    offline(monkeypatch)
    assert len(nearby.hotels(LAHORE, 31.5497, 74.3436)) == 3


def test_live_osm_off_never_calls_network(monkeypatch):
    monkeypatch.setattr(get_settings(), "live_osm", False)
    offline(monkeypatch)
    with pytest.raises(osm.OsmUnavailable):
        nearby.food(LAHORE, 31.5, 74.3)


def test_food_meal_prices_by_type(monkeypatch):
    overpass_returns(monkeypatch, FOOD)
    out = {f["name"]: f for f in nearby.food(LAHORE, 31.5497, 74.3436)}
    assert out["Tikka House"]["meal_pp"] == 700  # 1800 / 3 * 1.2
    assert out["Burger Point"]["meal_pp"] == 500  # 1800 / 3 * 0.8 = 480 -> 500
    assert all(f["estimated"] for f in out.values())


@pytest.mark.parametrize(
    "pref,first",
    [("desi", "Tikka House"), ("fast food", "Burger Point"), ("vegetarian", "Green Cafe"), ("anything", "Tikka House")],
)
def test_food_preference(monkeypatch, pref, first):
    overpass_returns(monkeypatch, FOOD)
    assert nearby.food(LAHORE, 31.5497, 74.3436, pref)[0]["name"] == first


def test_food_preference_without_match_returns_all(monkeypatch):
    overpass_returns(monkeypatch, FOOD)
    assert len(nearby.food(LAHORE, 31.5497, 74.3436, "sushi")) == 3


def test_geocode(monkeypatch):
    rows = [{"name": "Gulberg", "display_name": "Gulberg, Lahore", "lat": "31.51", "lon": "74.34"}]
    monkeypatch.setattr(osm.requests, "get", lambda *a, **k: Resp(rows))
    assert osm.geocode("  Gulberg   Lahore ") == {
        "name": "Gulberg",
        "address": "Gulberg, Lahore",
        "lat": 31.51,
        "lon": 74.34,
    }


def test_geocode_empty_or_unknown(monkeypatch):
    monkeypatch.setattr(osm.requests, "get", lambda *a, **k: Resp([]))
    assert osm.geocode("   ") is None
    assert osm.geocode("zzzz nowhere") is None


def test_chinese_cuisine_requires_chinese_or_a_matching_regional_label():
    assert nearby.matches({"cuisine": "cantonese", "kind": "restaurant", "name": "Jade"}, "chinese")
    assert not nearby.matches({"cuisine": "asian", "kind": "restaurant", "name": "Jade"}, "chinese")
    assert nearby.matches({"cuisine": "lebanese", "kind": "restaurant", "name": "Cedars"}, "lebanese")


def test_names_typed_in_small_letters_are_capitalised():
    from app.services.nearby import _place

    place = _place({"tags": {"name": "atiq  room", "tourism": "hotel"}, "lat": 1, "lon": 2})
    assert place["name"] == "Atiq Room"
    assert _place({"tags": {"name": "PC Hotel", "tourism": "hotel"}, "lat": 1, "lon": 2})["name"] == "PC Hotel"


def test_a_second_spot_at_the_same_landmark_comes_last():
    from app.agents.destination import siblings_last

    places = [
        {"id": "a", "name": "Attabad Lake"},
        {"id": "b", "name": "Attabad Lake Viewpoint"},
        {"id": "c", "name": "Baltit Fort"},
    ]
    assert [p["id"] for p in siblings_last(places, set())] == ["a", "c", "b"]
    assert [p["id"] for p in siblings_last(places, {"b"})] == ["a", "b", "c"]
