"""Edge cases for narration: odd inputs, missing or broken data, and boundaries."""

from __future__ import annotations

import json

import pytest

from app.db.models import AudioAsset
from app.db.session import SessionLocal
from app.heritage import audio_manifest as am
from app.heritage.catalog import Chapter, Place, select_text, split_sections
from app.heritage.scripts import select_facts, write_script
from app.heritage.voices import KokoroProvider, spoken_text
from app.narration.grounding import check, missing_from
from app.services.llm import FakeLLM

API = "/api/v1"
FORT = f"{API}/heritage/places/lahore_fort"


@pytest.fixture(autouse=True)
def no_committed_audio(monkeypatch):
    from app.api import heritage as heritage_api

    monkeypatch.setattr(heritage_api, "_synced", True)


@pytest.fixture
def clean_audio():
    yield
    with SessionLocal() as db:
        db.query(AudioAsset).delete()
        db.commit()


# ----------------------------------------------------------------------------- odd inputs to the API


@pytest.mark.parametrize(
    "place_id",
    ["..%2F..%2Fetc%2Fpasswd", "lahore_fort%00", "x" * 300, "LAHORE_FORT", "%20", "city:lahore"],
)
def test_unknown_or_hostile_place_ids_are_404_not_errors(client, auth, place_id):
    r = client.get(f"{API}/heritage/places/{place_id}", headers=auth)
    assert r.status_code == 404


def test_every_heritage_endpoint_needs_login(client):
    for method, url in [
        ("get", f"{API}/narration/voices"),
        ("get", f"{API}/heritage/trails"),
        ("get", f"{API}/heritage/places"),
        ("get", FORT),
        ("get", f"{FORT}/chapters/picture_wall"),
        ("post", f"{FORT}/chapters/picture_wall/audio"),
    ]:
        assert getattr(client, method)(url).status_code == 401, url


def test_voice_names_are_case_insensitive_and_blank_means_default(client, auth):
    assert client.get(f"{FORT}?voice=HEART", headers=auth).status_code == 200
    assert client.get(f"{FORT}?voice=", headers=auth).json()["voice"]["id"] == "heart"


def test_voices_that_are_not_offered_are_refused(client, auth):
    # Nicole is in voices.json but not offered: never served, never queued for recording.
    assert client.get(f"{FORT}?voice=nicole", headers=auth).status_code == 422
    assert client.post(f"{FORT}/chapters/picture_wall/audio?voice=nicole", headers=auth).status_code == 422
    assert client.get(f"{FORT}?voice={'x' * 500}", headers=auth).status_code == 422


def test_a_place_story_has_only_one_chapter(client, auth):
    assert client.get(f"{API}/heritage/places/lhr_minar/chapters/story", headers=auth).status_code == 200
    assert client.get(f"{API}/heritage/places/lhr_minar/chapters/alamgiri_gate", headers=auth).status_code == 404


def test_unknown_city_filter_returns_an_empty_list(client, auth):
    assert client.get(f"{API}/heritage/places?city=atlantis", headers=auth).json() == []


# ----------------------------------------------------------------------------- audio that is missing, old or broken


def test_ready_audio_whose_file_is_gone_is_not_offered(client, auth, clean_audio):
    from app.heritage.scripts import load_script

    version = load_script("lahore_fort", "picture_wall").version
    with SessionLocal() as db:
        db.add(AudioAsset(target="lahore_fort/picture_wall", script_version=version, voice_id="heart",
                          status="ready", path="/static/audio/narration/deleted.mp3", duration_ms=1000))  # fmt: skip
        db.commit()
    audio = client.get(f"{FORT}/chapters/picture_wall?voice=heart", headers=auth).json()["audio"]
    assert audio["status"] == "not_generated" and audio["url"] == ""


def test_asking_for_audio_that_exists_does_not_queue_it_again(client, auth, clean_audio):
    from app.heritage.scripts import load_script

    version = load_script("lahore_fort", "picture_wall").version
    with SessionLocal() as db:
        db.add(AudioAsset(target="lahore_fort/picture_wall", script_version=version, voice_id="emma",
                          status="ready", path="/static/audio/previews/emma.mp3", duration_ms=1000))  # fmt: skip
        db.commit()
    r = client.post(f"{FORT}/chapters/picture_wall/audio?voice=emma", headers=auth).json()
    assert r["status"] == "ready"
    with SessionLocal() as db:
        assert db.query(AudioAsset).filter_by(target="lahore_fort/picture_wall", voice_id="emma").count() == 1


def test_a_broken_or_odd_manifest_never_breaks_the_api(tmp_path, clean_audio):
    with SessionLocal() as db:
        bad = tmp_path / "bad.json"
        bad.write_text("{ not json", encoding="utf-8")
        assert am.sync_manifest(db, bad) == 0
        assert am.sync_manifest(db, tmp_path / "missing.json") == 0
        odd = tmp_path / "odd.json"
        odd.write_text(json.dumps({"audio": [{"target": "x/y"}, "not a record", {"path": None}]}), encoding="utf-8")
        assert am.sync_manifest(db, odd) == 0


# ----------------------------------------------------------------------------- text edge cases

PLACE = Place("p", "Old Bridge", "Riverton", "", "", (Chapter("c", "The bridge", ()),))


def test_sources_with_nothing_to_narrate_give_no_script():
    for text in ["", "   ", "Short.\nToo short.", "Manora may refer to:\n\nManora, Karachi\nManora Island"]:
        assert write_script(PLACE, PLACE.chapters[0], text, [], FakeLLM(json_answer=None)) is None, text


def test_unicode_and_diacritics_survive_the_pipeline():
    facts = select_facts("It contains 414 fountains, which discharge into wide marble pools, each known as a haūz.")
    assert facts and "haūz" in facts[0]
    assert check([facts[0]], facts[0], []).kept == [facts[0]]


def test_year_ranges_and_number_words_are_understood():
    source = "It was built in 1631-32 and has eight minarets."
    assert check(["It was finished in 1632."], source, []).kept  # 1631-32 also means 1632
    assert check(["It has 8 minarets."], source, []).kept  # "eight" in the source
    assert check(["It has nine minarets."], source, []).dropped  # a number the source does not have
    assert missing_from("It has eight minarets.", "It has minarets.")  # the number was lost


def test_model_answers_of_the_wrong_shape_fall_back_to_the_source():
    source = "The Old Bridge is a stone bridge over the river in Riverton."
    for answer in [{"spoken": 42}, {"spoken": None}, {"wrong": "key"}, ["a list"], "text", {"spoken": ""}]:
        s = write_script(PLACE, PLACE.chapters[0], source, [], FakeLLM(json_answer=answer))
        assert s is not None and s.sentences[1] == {**s.sentences[1], "text": source, "origin": "source"}, answer


def test_overlong_sentences_are_not_spoken():
    long_fact = "The bridge " + " ".join(["and its stones"] * 20) + " stand."
    assert select_facts(long_fact) == []
    assert check([long_fact], long_fact, []).dropped[0]["reason"] == "too long to speak naturally"


def test_mentions_match_word_starts_and_skip_fragments():
    from app.heritage.catalog import SourceRef

    text = (
        "The gateway is large and old and stands tall here.\n"
        "The Gate faces the old city and is very wide indeed.\n"
        "Gate list item\n"
        "The agate stones here are found nowhere else nearby."
    )
    picked = select_text({"sections": [("", text)]}, SourceRef(page="x", mentions=("gate",)))
    # Word starts match ("gateway", "Gate"); "agate" does not; a short fragment line is skipped.
    assert picked == (
        "The gateway is large and old and stands tall here.\nThe Gate faces the old city and is very wide indeed."
    )
    assert split_sections("") == []


def test_speech_text_handles_symbols_and_never_double_wraps_pronunciations():
    assert spoken_text("") == ""
    assert spoken_text("49 °C & 12 km") == "49 degrees Celsius and 12 kilometres"
    k = KokoroProvider(pronunciations={"Jahangir": "ʤəhˈɑŋɡiɹ"})
    assert k.with_pronunciations("Jahangiri Mahal") == "Jahangiri Mahal"  # only the whole word
    assert k.with_pronunciations("Jahangir's son") == "[Jahangir](/ʤəhˈɑŋɡiɹ/)'s son"
