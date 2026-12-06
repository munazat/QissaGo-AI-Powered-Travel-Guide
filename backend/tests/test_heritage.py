"""Historical trails: catalogue, sources, scripts, voices, audio records and the API."""

from __future__ import annotations

import json

import pytest

from app.db.models import AudioAsset
from app.db.session import SessionLocal
from app.heritage import scripts as scripts_module
from app.heritage.catalog import (
    Chapter,
    Place,
    SourceRef,
    chapter_source,
    load_catalog,
    load_snapshot,
    parse_catalog,
    select_text,
    split_sections,
)
from app.heritage.scripts import Script, load_script, select_facts, write_script
from app.heritage.voices import KokoroProvider, load_voices, parse_voices, spoken_text
from app.services.llm import FakeLLM

API = "/api/v1"


@pytest.fixture(autouse=True)
def no_committed_audio(monkeypatch):
    """API tests decide what audio exists; the committed recordings list is tested on its own."""
    from app.api import heritage as heritage_api

    monkeypatch.setattr(heritage_api, "_synced", True)


# ----------------------------------------------------------------------------- catalogue


def test_catalog_has_three_trails_and_ten_places():
    c = load_catalog()
    assert [t.id for t in c.trails] == ["lahore", "north", "sindh"]
    assert sum(len(t.place_ids) for t in c.trails) == 10
    assert all(len(p.chapters) >= 2 for p in c.places.values())


def test_every_sub_chapter_has_stored_sources():
    """Every Wikipedia page the trails cite is saved with its revision, and every sub-chapter
    finds text to narrate from."""
    c = load_catalog()
    for place in c.places.values():
        assert load_snapshot(place.page)["revision"], place.page
        for chapter in place.chapters:
            src = chapter_source(chapter, {"lhr_food_street": {"name": "x", "description": "y" * 50, "wiki_url": ""},
                                           "hun_baltit_fort": {"name": "x", "description": "y" * 50, "wiki_url": ""}})  # fmt: skip
            assert src.text.strip(), f"{place.id}/{chapter.id}"
            assert all(r["url"] or r["title"].startswith("QissaGo") for r in src.references)


def test_catalog_rejects_bad_data():
    base = {"trails": [{"id": "t", "title": "T", "places": ["p"]}],
            "places": [{"id": "p", "title": "P", "page": "P", "chapters": [{"id": "a", "title": "A"}]}]}  # fmt: skip
    assert parse_catalog(base).trail_of == {"p": "t"}
    with pytest.raises(ValueError):
        parse_catalog({**base, "trails": [{"id": "t", "title": "T", "places": ["missing"]}]})
    dup = json.loads(json.dumps(base))
    dup["places"][0]["chapters"].append({"id": "a", "title": "Again"})
    with pytest.raises(ValueError):
        parse_catalog(dup)


def test_sections_and_sentence_level_mentions():
    text = "Lead text here about the fort and more words.\n\n\n== History ==\nThe fort is old and grand.\n\n== Gates ==\nThe Sohail Gate faces south and is tall. It is the main gate. Other gates exist too and are small.\n\n== References ==\nx"  # noqa: E501
    sections = split_sections(text)
    assert [h for h, _ in sections] == ["", "History", "Gates", "References"]
    snap = {"sections": sections}
    assert "Sohail" not in select_text(snap, SourceRef(page="x", sections=("History",)))
    picked = select_text(snap, SourceRef(page="x", mentions=("Sohail",)))
    assert picked == "The Sohail Gate faces south and is tall.\nIt is the main gate."  # follows on, nothing else


# ----------------------------------------------------------------------------- scripts

SOURCE = (
    "The Old Bridge is a stone bridge over the river in Riverton.\n"
    "It was completed in 1932 by the town council of Riverton.\n"
    "The bridge has 8 arches across the river.\n"
    "All together the bridge has 8 arches over water."
)
PLACE = Place("old_bridge", "Old Bridge", "Riverton", "", "", (Chapter("arches", "The arches", ()),))


def test_select_facts_drops_repeats_and_fragments():
    facts = select_facts(SOURCE + "\nToo short.")
    assert facts == [
        "The Old Bridge is a stone bridge over the river in Riverton.",
        "It was completed in 1932 by the town council of Riverton.",
        "The bridge has 8 arches across the river.",
    ]


def faithful(system: str, user: str) -> dict:
    fact = user.split('"')[1]
    return {"spoken": f"Look closer. {fact}"}


def test_script_keeps_true_retellings_and_one_lead_in():
    s = write_script(PLACE, PLACE.chapters[0], SOURCE, [{"title": "t"}], FakeLLM(json_answer=faithful))
    roles = [x["role"] for x in s.sentences]
    assert roles[0] == "hook" and roles[-1] == "closing"
    # Openings and closings are fixed narrator lines; every fact is the model's checked retelling.
    assert s.sentences[0]["origin"] == s.sentences[-1]["origin"] == "persona"
    assert all(x["origin"] == "model" for x in s.sentences if x["role"] == "fact")
    texts = [x["text"] for x in s.sentences]
    assert texts.count("Look closer.") == 1  # a lead-in is not repeated
    assert s.sentences[-2]["pause_ms"] == scripts_module.PAUSES["last_fact"]
    assert s.generated_by == "fake-model" and s.version == 1


def test_script_replaces_invented_details_and_atmosphere():
    def inventive(system: str, user: str) -> dict:
        if "1932" in user:
            return {"spoken": "It was completed in 1931 by Brunel."}  # wrong year, invented name
        return {"spoken": "The shadows whisper. " + user.split('"')[1]}  # invented atmosphere lead-in

    s = write_script(PLACE, PLACE.chapters[0], SOURCE, [], FakeLLM(json_answer=inventive))
    assert s.sentences[0]["origin"] == "persona" and s.sentences[-1]["origin"] == "persona"
    year = next(x for x in s.sentences if "1932" in x["text"])
    assert year["origin"] == "source" and year["text"] == "It was completed in 1932 by the town council of Riverton."
    assert not any("1931" in x["text"] or "shadows" in x["text"] for x in s.sentences)
    assert len(s.dropped) >= 1


def test_script_without_model_reads_the_sources():
    s = write_script(PLACE, PLACE.chapters[0], SOURCE, [], FakeLLM(json_answer=None))
    assert s.generated_by == "source-text"
    assert [x["origin"] for x in s.sentences[1:-1]] == ["source"] * 3


def test_script_version_changes_only_with_the_text(tmp_path, monkeypatch):
    monkeypatch.setattr(scripts_module, "SCRIPTS_DIR", tmp_path)
    first = write_script(PLACE, PLACE.chapters[0], SOURCE, [], FakeLLM(json_answer=faithful))
    scripts_module.save_script(first)
    again = write_script(PLACE, PLACE.chapters[0], SOURCE, [], FakeLLM(json_answer=faithful), previous=first)
    assert again.version == 1
    changed = write_script(PLACE, PLACE.chapters[0], SOURCE + "\nThe bridge is painted every spring by volunteers.",
                           [], FakeLLM(json_answer=faithful), previous=first)  # fmt: skip
    assert changed.version == 2 and changed.history[0]["version"] == 1
    assert Script.from_dict(changed.to_dict()).text == changed.text
    assert load_script("old_bridge", "arches").version == 1


# ----------------------------------------------------------------------------- voices


def test_voices_have_several_male_and_female_narrators():
    v = load_voices()
    genders = [x.gender for x in v.voices.values()]
    assert genders.count("female") >= 3 and genders.count("male") >= 3
    assert v.default_voice in v.voices and v.voices[v.default_voice].offered
    from app.heritage.voices import offered

    narrators = offered(v)
    assert sum(x.gender == "female" for x in narrators) >= 1 and sum(x.gender == "male" for x in narrators) >= 1
    assert {x.id for x in narrators} == {"heart", "emma", "michael"}
    assert "provider_voice" not in v.voices["heart"].public()  # provider ids stay in the data file
    with pytest.raises(ValueError):
        parse_voices({"default_voice": "nobody", "voices": []})


def test_text_is_prepared_for_speech():
    assert spoken_text('temperatures over 49 °C, "the wall" & 15 m high') == (
        "temperatures over 49 degrees Celsius, the wall and 15 metres high"
    )
    k = KokoroProvider(pronunciations={"Jahangir": "ʤəhˈɑŋɡiɹ"})
    once = k.with_pronunciations("Emperor Jahangir built it.")
    assert once == "Emperor [Jahangir](/ʤəhˈɑŋɡiɹ/) built it."
    assert k.with_pronunciations(once) == once  # never wrapped twice


# ----------------------------------------------------------------------------- API


@pytest.fixture
def audio_rows():
    made = []

    def add(**kw):
        with SessionLocal() as db:
            row = AudioAsset(**kw)
            db.add(row)
            db.commit()
            made.append(row.id)

    yield add
    with SessionLocal() as db:
        db.query(AudioAsset).delete()
        db.commit()


def test_voices_endpoint_offers_only_fully_recorded_narrators(client, auth, audio_rows, monkeypatch):
    from app.heritage import service

    assert client.get(f"{API}/narration/voices").status_code == 401
    monkeypatch.setattr(service, "current_versions", lambda: {"lahore_fort/gate": 2, "lhr_minar/story": 1})
    for voice in ("heart", "michael"):
        audio_rows(target="preview", voice_id=voice, status="ready", path=f"/static/audio/previews/{voice}.mp3",
                   duration_ms=12000, provider="kokoro")  # fmt: skip
    for target, version in (("lahore_fort/gate", 2), ("lhr_minar/story", 1)):
        audio_rows(target=target, script_version=version, voice_id="heart", status="ready", path="/x.mp3")
    audio_rows(target="lahore_fort/gate", script_version=1, voice_id="michael", status="ready", path="/x.mp3")  # old
    audio_rows(target="lhr_minar/story", script_version=1, voice_id="michael", status="ready", path="/x.mp3")

    body = client.get(f"{API}/narration/voices", headers=auth).json()
    by_id = {v["id"]: v for v in body["voices"]}
    assert set(by_id) == {"heart", "emma", "michael"}  # offered narrators only
    assert by_id["heart"]["available"] and (by_id["heart"]["recorded"], by_id["heart"]["total"]) == (2, 2)
    assert not by_id["michael"]["available"] and by_id["michael"]["recorded"] == 1  # an old version does not count
    assert not by_id["emma"]["available"]  # no preview, nothing recorded
    assert body["providers"]["kokoro"]["markup"]["ssml"] is False


def test_trails_and_places(client, auth):
    trails = client.get(f"{API}/heritage/trails", headers=auth).json()
    lahore = trails[0]
    assert lahore["title"] == "The Lahore Trail" and lahore["places"][0]["id"] == "lahore_fort"
    assert lahore["places"][0]["intro"] and lahore["places"][0]["chapter_count"] == 5
    others = client.get(f"{API}/heritage/places", headers=auth).json()
    ids = {p["id"] for p in others}
    assert "lhr_fort" not in ids  # narrated in depth by the trail instead
    assert all(p["chapter_count"] == 1 for p in others)


def test_place_chapter_and_audio_status(client, auth, audio_rows):
    # A QissaGo place that a trail covers opens the trail place.
    place = client.get(f"{API}/heritage/places/lhr_fort?voice=heart", headers=auth).json()
    assert place["id"] == "lahore_fort" and place["trail_id"] == "lahore"
    picture = next(c for c in place["chapters"] if c["id"] == "picture_wall")
    assert picture["has_script"] and picture["audio"]["status"] == "not_generated"

    version = load_script("lahore_fort", "picture_wall").version
    audio_rows(target="lahore_fort/picture_wall", script_version=version, voice_id="heart", status="ready",
               path="/static/audio/previews/heart.mp3", duration_ms=40000, segments=[{"start_ms": 400, "end_ms": 5000}])  # fmt: skip
    ch = client.get(f"{API}/heritage/places/lahore_fort/chapters/picture_wall?voice=heart", headers=auth).json()
    assert ch["audio"] == {"status": "ready", "url": "/static/audio/previews/heart.mp3", "duration_ms": 40000,
                           "segments": [{"start_ms": 400, "end_ms": 5000}]}  # fmt: skip
    assert ch["script"]["version"] == version and ch["script"]["references"][0]["revision"]
    other = client.get(f"{API}/heritage/places/lahore_fort/chapters/picture_wall?voice=michael", headers=auth).json()
    assert other["audio"]["status"] == "not_generated" and other["audio"]["url"] == ""


def test_requesting_missing_audio_marks_it_pending_once(client, auth, audio_rows):
    url = f"{API}/heritage/places/lahore_fort/chapters/picture_wall/audio?voice=emma"
    assert client.post(url, headers=auth).json()["status"] == "pending"
    assert client.post(url, headers=auth).json()["status"] == "pending"
    with SessionLocal() as db:
        assert db.query(AudioAsset).filter_by(target="lahore_fort/picture_wall", voice_id="emma").count() == 1


def test_heritage_errors(client, auth):
    assert client.get(f"{API}/heritage/trails").status_code == 401
    assert client.get(f"{API}/heritage/places/nowhere", headers=auth).status_code == 404
    assert client.get(f"{API}/heritage/places/lahore_fort/chapters/nothing", headers=auth).status_code == 404
    assert client.get(f"{API}/heritage/places/lahore_fort?voice=pirate", headers=auth).status_code == 422


def test_openings_vary_and_reframing_versions_the_script():
    from app.heritage.scripts import frame_lines, reframe

    place = Place("p", "P", "", "", "", tuple(Chapter(f"c{i}", f"C{i}", ()) for i in range(4)))
    hooks = {frame_lines(place, c)[0]["text"] for c in place.chapters}
    assert len(hooks) == 4  # neighbouring chapters do not open the same way
    s = write_script(PLACE, PLACE.chapters[0], SOURCE, [], FakeLLM(json_answer=faithful))
    assert reframe(s, PLACE, PLACE.chapters[0]) is s  # already framed: same version
    s.sentences[0] = {"text": "The builder hummed softly.", "origin": "model", "role": "hook", "pause_ms": 900}
    fixed = reframe(s, PLACE, PLACE.chapters[0])
    assert fixed.version == 2 and fixed.sentences[0]["origin"] == "persona"


# ----------------------------------------------------------------------------- committed audio


def test_committed_recordings_are_registered_once_and_only_if_present(tmp_path, monkeypatch, audio_rows):
    from app.heritage import audio_manifest as am

    monkeypatch.setattr(am, "BACKEND_DIR", tmp_path)
    present = tmp_path / "static/audio/narration/x/v1-heart.mp3"
    present.parent.mkdir(parents=True)
    present.write_bytes(b"mp3")
    entry = {"target": "lahore_fort/picture_wall", "script_version": 9, "voice_id": "heart", "provider": "kokoro",
             "text_hash": "h", "path": "/static/audio/narration/x/v1-heart.mp3", "duration_ms": 5000,
             "size_bytes": 3, "segments": [{"start_ms": 0, "end_ms": 4000}]}  # fmt: skip
    missing = {**entry, "voice_id": "george", "path": "/static/audio/narration/x/v1-george.mp3"}
    manifest = tmp_path / "audio_manifest.json"
    manifest.write_text(json.dumps({"audio": [entry, missing]}), encoding="utf-8")
    with SessionLocal() as db:
        assert am.sync_manifest(db, manifest) == 1  # the george file is not on this machine
        assert am.sync_manifest(db, manifest) == 0  # already registered
        row = db.query(AudioAsset).filter_by(target="lahore_fort/picture_wall", script_version=9).one()
        assert row.status == "ready" and row.segments == entry["segments"]
        out = tmp_path / "out.json"
        assert am.export_manifest(db, out) == 1
        assert json.loads(out.read_text())["audio"][0]["voice_id"] == "heart"
