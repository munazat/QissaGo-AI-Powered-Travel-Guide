"""Location resolving and nearby hotels/food endpoints."""

import pytest

from app.services import location, nearby, osm

API = "/api/v1"


@pytest.fixture
def no_network(monkeypatch):
    def down(*a, **k):
        raise osm.OsmUnavailable("down")

    monkeypatch.setattr(osm, "geocode", down)
    monkeypatch.setattr(nearby, "hotels", down)
    monkeypatch.setattr(nearby, "food", down)


def test_needs_login(client):
    assert client.post(f"{API}/location/resolve", json={"lat": 33.7, "lon": 73.0}).status_code == 401


def test_gps_in_islamabad(client, auth):
    r = client.post(f"{API}/location/resolve", headers=auth, json={"lat": 33.69, "lon": 73.05}).json()
    assert r["city_id"] == "islamabad" and r["in_city"] is True


def test_gps_between_cities_is_not_in_city(client, auth):
    # on the motorway, ~100 km from both Lahore and Islamabad
    r = client.post(f"{API}/location/resolve", headers=auth, json={"lat": 32.6, "lon": 73.6}).json()
    assert r["in_city"] is False and r["city_id"]


def test_gps_outside_pakistan_has_no_city(client, auth):
    r = client.post(f"{API}/location/resolve", headers=auth, json={"lat": 51.5, "lon": -0.12}).json()
    assert r["city_id"] is None


@pytest.mark.parametrize("text,city", [("Lahore", "lahore"), ("karachii", "karachi"), ("isb", "islamabad")])
def test_typed_city_with_typos(client, auth, text, city):
    r = client.post(f"{API}/location/resolve", headers=auth, json={"text": text})
    assert r.status_code == 200 and r.json()["city_id"] == city


def test_typed_address_uses_geocoder(client, auth, monkeypatch):
    monkeypatch.setattr(osm, "geocode", lambda t: {"name": "Gulberg", "address": "", "lat": 31.51, "lon": 74.34})
    r = client.post(f"{API}/location/resolve", headers=auth, json={"text": "Gulberg III"}).json()
    assert r["city_id"] == "lahore" and r["name"] == "Gulberg"


def test_unknown_place(client, auth, monkeypatch):
    monkeypatch.setattr(osm, "geocode", lambda t: None)
    assert client.post(f"{API}/location/resolve", headers=auth, json={"text": "Atlantis"}).status_code == 404


@pytest.mark.parametrize("body", [{}, {"text": "   "}, {"lat": 31.5}, {"lat": 100, "lon": 74}])
def test_location_bad_input(client, auth, body):
    assert client.post(f"{API}/location/resolve", headers=auth, json=body).status_code == 422


def test_address_search_offline(client, auth, no_network):
    assert client.post(f"{API}/location/resolve", headers=auth, json={"text": "Gulberg III"}).status_code == 503


def test_hotels_endpoint(client, auth, monkeypatch):
    seen = {}

    def fake(city, lat, lon, tier=None):
        seen.update(city=city["id"], tier=tier)
        return [{"name": "Mall Inn", "price_per_night": 6000, "estimated": True}]

    monkeypatch.setattr(nearby, "hotels", fake)
    r = client.get(
        f"{API}/nearby/hotels", headers=auth, params={"city": "lahore", "lat": 31.55, "lon": 74.34, "tier": "budget"}
    )
    assert r.status_code == 200 and r.json()[0]["estimated"] is True
    assert seen == {"city": "lahore", "tier": "budget"}


def test_hotels_bad_tier_or_city(client, auth):
    q = {"city": "lahore", "lat": 31.55, "lon": 74.34}
    assert client.get(f"{API}/nearby/hotels", headers=auth, params={**q, "tier": "cheap"}).status_code == 422
    assert client.get(f"{API}/nearby/hotels", headers=auth, params={**q, "city": "atlantis"}).status_code == 404


def test_food_endpoint(client, auth, monkeypatch):
    monkeypatch.setattr(nearby, "food", lambda city, lat, lon, pref=None: [{"name": "Tikka House", "pref": pref}])
    r = client.get(
        f"{API}/nearby/food", headers=auth, params={"city": "lahore", "lat": 31.55, "lon": 74.34, "pref": "Desi"}
    )
    assert r.json()[0]["pref"] == "desi"


def test_nearby_offline_gives_clear_message(client, auth, no_network):
    q = {"city": "lahore", "lat": 31.55, "lon": 74.34}
    for path in ("hotels", "food"):
        r = client.get(f"{API}/nearby/{path}", headers=auth, params=q)
        assert r.status_code == 503 and "not available" in r.json()["detail"]


def test_nearest_city_helper(catalog):
    city, km = location.nearest_city(catalog, 24.86, 67.0)
    assert city["id"] == "karachi" and km < 10
