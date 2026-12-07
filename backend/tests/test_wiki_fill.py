"""A14: missing photos and descriptions are filled from Wikipedia at plan time, with the
credit and licence kept; a slow or missing service never blocks the plan. No internet here:
the HTTP calls are faked."""

import time

import pytest
import requests

from app.services import osm, wiki_fill

PAGE = "https://en.wikipedia.org/wiki/Noor_Mahal"
SUMMARY = {
    "type": "standard",
    "extract": "Noor Mahal is a palace in Bahawalpur. It was built in 1872. It is now a museum.",
    "content_urls": {"desktop": {"page": PAGE}},
    "thumbnail": {"source": "https://upload.wikimedia.org/a/b/320px-Noor_Mahal.jpg"},
    "originalimage": {"source": "https://upload.wikimedia.org/a/b/Noor_Mahal.jpg"},
}
META = {
    "query": {
        "pages": {
            "1": {
                "imageinfo": [
                    {
                        "extmetadata": {
                            "Artist": {"value": '<a href="x">Jane Doe</a>'},
                            "LicenseShortName": {"value": "CC BY-SA 4.0"},
                        }
                    }
                ]
            }
        }
    }
}


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def stop(**kw):
    return {"kind": "stop", "name": "Noor Mahal", "wiki_url": PAGE, "image": "", "description": "", **kw}


@pytest.fixture
def online(monkeypatch):
    calls = []

    def get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if "rest_v1" in url:
            return Resp(200, SUMMARY) if "Noor_Mahal" in url else Resp(404, {})
        return Resp(200, META)

    monkeypatch.setattr(wiki_fill.requests, "get", get)
    return calls


def test_fetch_reads_text_photo_author_and_licence(online):
    found = wiki_fill.fetch("Noor_Mahal")
    assert found["description"] == "Noor Mahal is a palace in Bahawalpur. It was built in 1872."
    assert found["image"] == "https://upload.wikimedia.org/a/b/800px-Noor_Mahal.jpg"
    assert found["author"] == "Jane Doe" and found["licence"] == "CC BY-SA 4.0" and found["page"] == PAGE


def test_missing_page_gives_nothing(online):
    assert wiki_fill.fetch("No_such_place") == {}


def test_photo_without_licence_is_not_used(monkeypatch):
    def get(url, params=None, headers=None, timeout=None):
        return Resp(200, SUMMARY) if "rest_v1" in url else Resp(200, {"query": {"pages": {"1": {}}}})

    monkeypatch.setattr(wiki_fill.requests, "get", get)
    found = wiki_fill.fetch("Noor_Mahal")
    assert "image" not in found and found["description"]


def test_fill_adds_photo_and_text_with_credit():
    s = stop()
    found = {
        "page": PAGE,
        "description": "A palace.",
        "image": "https://upload.wikimedia.org/x.jpg",
        "author": "Jane Doe",
        "licence": "CC BY-SA 4.0",
    }
    assert wiki_fill.fill([s], find=lambda t: found) == 1
    assert s["image"] == "https://upload.wikimedia.org/x.jpg"
    assert s["image_credit"] == "Jane Doe, via Wikimedia Commons" and s["image_license"] == "CC BY-SA 4.0"
    assert s["image_source"] == PAGE
    assert s["description"] == "A palace." and s["description_license"] == "CC BY-SA 4.0"


def test_fill_keeps_what_the_place_already_has():
    s = stop(image="/static/images/pois/noor.jpg", image_credit="Our own", description="Ours.")
    assert wiki_fill.fill([s], find=lambda t: pytest.fail("no lookup needed")) == 0
    assert s["image"] == "/static/images/pois/noor.jpg" and s["description"] == "Ours."


def test_title_from_the_wiki_link_or_the_name():
    assert wiki_fill._title(stop()) == "Noor_Mahal"
    assert wiki_fill._title({"name": "Farukh  Mahal", "wiki_url": ""}) == "Farukh_Mahal"


def test_service_down_keeps_the_placeholder(monkeypatch):
    def down(url, **kw):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(wiki_fill.requests, "get", down)
    s = stop()
    assert wiki_fill.fill([s]) == 0  # LIVE_OSM is off in tests and nothing is cached: no photo, no error
    assert s["image"] == "" and s["description"] == ""


def test_slow_service_does_not_block():
    def slow(title):
        time.sleep(3)
        return {"description": "late"}

    s = stop()
    started = time.perf_counter()
    assert wiki_fill.fill([s], seconds=0.2, find=slow) == 0
    assert time.perf_counter() - started < 1.5 and s["description"] == ""


def test_lookup_uses_the_cache(monkeypatch, online):
    monkeypatch.setattr(osm.get_settings(), "live_osm", True)
    first = wiki_fill.lookup("Noor_Mahal")
    calls = len(online)
    assert wiki_fill.lookup("Noor_Mahal") == first and len(online) == calls  # second time from disk


def test_plans_get_filled(catalog, monkeypatch):
    import datetime as dt

    from app.agents.orchestrator import Orchestrator
    from app.schemas.preferences import TripPreferences

    prefs = TripPreferences(
        city="bahawalpur",
        days=2,
        start_date=dt.date.today() + dt.timedelta(days=9),
        group_type="solo",
        group_size=1,
        budget=200000,
        interests_answered=True,
    )
    plans = Orchestrator().run(prefs, catalog)["plans"]
    missing = [i for p in plans for d in p["plan"]["days"] for i in d["items"] if wiki_fill.needs(i)]
    assert missing  # Bahawalpur has places without a bundled photo or text
    found = {"page": PAGE, "description": "Filled.", "image": "https://x/y.jpg", "author": "A", "licence": "CC0"}
    monkeypatch.setattr(wiki_fill, "lookup", lambda t: found)
    assert wiki_fill.fill_plans(plans) > 0
    assert all(i["description"] and i["image"] for i in missing)
    fresh = {p["id"]: p for p in catalog.pois("bahawalpur")}
    assert any(
        not fresh[i["id"]]["image"] or not fresh[i["id"]]["description"] for i in missing
    )  # the shared catalog is not changed
