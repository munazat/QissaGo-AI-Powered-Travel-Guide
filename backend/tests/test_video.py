"""Travel videos (FR-V1, FR-V2, UC-18, UC-19): templates, storyboard, rendering and the API."""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import subprocess
from pathlib import Path

import pytest

from app.core.security import read_token
from app.video import jobs, media, render, storyboard

STATIC = Path(__file__).resolve().parents[1] / "static"
PHOTO = STATIC / "images" / "pois" / "mur_ayubia_national_park.jpg"
CITY = STATIC / "images" / "cities" / "murree.jpg"
needs_ffmpeg = pytest.mark.skipif(not render.ffmpeg_path(), reason="FFmpeg is not available")


def stop(i: int, **extra) -> dict:
    return {
        "kind": "stop",
        "id": f"p{i}",
        "city_id": "murree",
        "name": f"Place {i}",
        "category": "viewpoint",
        "priority": 2,
        "start": "09:00",
        "end": "10:00",
        "description": f"Place {i} is a hill. It is green.",
        "image": "/static/images/pois/mur_ayubia_national_park.jpg",
        "image_credit": "Someone",
        "image_license": "CC BY-SA 4.0",
        **extra,
    }


def plan(*days: list[dict]) -> dict:
    return {"days": [{"day": n, "items": items} for n, items in enumerate(days, 1)]}


def build(template_id: str, p: dict, days: int | None = None) -> list[storyboard.Scene]:
    t = storyboard.load_templates()[template_id]
    return storyboard.build(
        t,
        title="Balanced Explorer",
        cities=["Murree"],
        start=dt.date(2027, 1, 5),
        days=days or len(p["days"]),
        plan=p,
        photo=lambda s: PHOTO if s.get("image") else None,
        city_photo=lambda c: (CITY, "City Photographer"),
        city_names={"murree": "Murree"},
    )


def quick(t: storyboard.Template, size: tuple[int, int] | None = None) -> storyboard.Template:
    """The same style, with short scenes, so a render takes a second."""
    pacing = {
        **t.pacing,
        "title_seconds": 0.5,
        "stop_seconds": 0.5,
        "day_seconds": 0.5 if t.pacing["day_seconds"] else 0,
        "end_seconds": 0.5,
        "fade_seconds": 0.1,
    }
    style = {**t.style, **({"width": size[0], "height": size[1]} if size else {})}
    return dataclasses.replace(t, pacing=pacing, style=style)


def probe(path: Path) -> tuple[str, float]:
    """(WxH, seconds) of a video, read from FFmpeg's description of it."""
    said = subprocess.run(
        [render.ffmpeg_path(), "-hide_banner", "-i", str(path)], capture_output=True, text=True
    ).stderr
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", said).groups()
    size = re.search(r"Video: .*?, (\d{2,5}x\d{2,5})[ ,\n]", said).group(1)
    return size, int(h) * 3600 + int(m) * 60 + float(s)


# ----------------------------------------------------------------------------- templates (FR-V1)
def test_three_templates_each_with_its_own_pacing_and_style():
    templates = storyboard.load_templates()
    assert set(templates) == {"highlights", "day_by_day", "story"}
    paces = {t.pacing["stop_seconds"] for t in templates.values()}
    assert len(paces) == 3
    assert templates["highlights"].portrait and not templates["story"].portrait
    for t in templates.values():
        for font in (t.style["title_font"], t.style["body_font"]):
            assert (render.FONTS / f"{font}.ttf").is_file()


# ----------------------------------------------------------------------------- storyboard
def test_a_storyboard_has_a_title_the_stops_in_order_and_credits():
    scenes = build("story", plan([stop(1), stop(2)], [stop(3)]))
    assert [s.kind for s in scenes] == ["title", "stop", "stop", "stop", "credits"]
    assert scenes[0].heading == "Murree" and "3 days" not in scenes[0].line and "2 days" in scenes[0].line
    assert [s.heading for s in scenes[1:4]] == ["Place 1", "Place 2", "Place 3"]
    assert [s.label for s in scenes[1:4]] == ["DAY 1", "DAY 1", "DAY 2"]
    assert scenes[1].line == "Place 1 is a hill."  # the first sentence of its source text
    assert scenes[-1].heading == "Made with QissaGo"
    assert "Place 1: Someone, CC BY-SA 4.0" in scenes[-1].lines


def test_day_by_day_has_a_card_for_each_day_and_shows_times():
    scenes = build("day_by_day", plan([stop(1), {"kind": "break", "title": "Lunch"}, stop(2)], [stop(3)]))
    kinds = [s.kind for s in scenes]
    assert kinds == ["title", "day", "stop", "stop", "day", "stop", "credits"]
    assert scenes[1].heading == "Day 1" and "Tuesday 05 January" in scenes[1].line and "2 stops" in scenes[1].line
    assert scenes[2].line == "09:00 – 10:00 · Viewpoint"


def test_a_short_reel_keeps_the_must_sees_with_photos_in_trip_order():
    stops = [stop(i, priority=1, image="") for i in range(1, 9)]
    stops[5] = stop(6, priority=3)
    stops[2] = stop(3, priority=1)  # has a photo
    scenes = build("highlights", plan(stops[:4], stops[4:]))
    picked = [s.heading for s in scenes if s.kind == "stop"]
    assert len(picked) == 8  # fewer stops than the limit: all of them
    long = plan([stop(i, priority=1, image="") for i in range(1, 13)], [stop(13, priority=3), stop(14, priority=1)])
    picked = [s.heading for s in build("highlights", long) if s.kind == "stop"]
    assert len(picked) == 10 and "Place 13" in picked and "Place 14" in picked
    assert picked == sorted(picked, key=lambda n: int(n.split()[1]))  # still in trip order


def test_a_stop_without_a_photo_gets_a_soft_city_backdrop_and_no_false_credit():
    scenes = build("story", plan([stop(1, image="", image_credit="", image_license=""), stop(2)]))
    first = scenes[1]
    assert first.backdrop and first.image == CITY and first.credit == ""
    credits = scenes[-1].lines
    assert "Murree (backgrounds): City Photographer" in credits
    assert len([c for c in credits if c.startswith("Murree")]) == 1  # the cover and backdrops: one line


def test_a_place_repeated_in_the_plan_appears_once():
    scenes = build("story", plan([stop(1), stop(2)], [stop(1)]))
    assert [s.heading for s in scenes if s.kind == "stop"] == ["Place 1", "Place 2"]


@pytest.mark.parametrize(
    "description,line",
    [
        ("Badshahi Mosque (Urdu: بادشاہی مسجد) is a mosque. It is big.", "Badshahi Mosque is a mosque."),
        ("", ""),
        (
            "Ayubia National Park, also known as Ayubia, is a protected area of 3,312 hectares located in "
            "Abbottabad District, Khyber Pakhtunkhwa province of Pakistan, and it has many walking trails and birds.",
            "Ayubia National Park, also known as Ayubia, is a protected area of 3,312 hectares located in "
            "Abbottabad District…",  # cut at a clause, never inside "3,312"
        ),
    ],
)
def test_the_line_under_a_stop_is_its_own_source_sentence(description, line):
    assert storyboard.stop_line({"description": description}) == line


def test_an_empty_plan_cannot_become_a_video():
    with pytest.raises(ValueError, match="no places"):
        build("story", plan([{"kind": "break", "title": "Lunch"}]))


def test_the_timeline_adds_up():
    scenes = build("highlights", plan([stop(1), stop(2)]))
    times = storyboard.timeline(scenes)
    assert times[0][1] == 0 and times[-1][2] == storyboard.duration(scenes)
    assert all(a[2] == b[1] for a, b in zip(times, times[1:], strict=False))


# ----------------------------------------------------------------------------- media
def test_media_reads_only_the_static_folder_and_only_wikimedia(tmp_path, monkeypatch):
    assert media.local("/static/images/pois/mur_ayubia_national_park.jpg") == PHOTO.resolve()
    assert media.local("/static/../app/main.py") is None
    assert media.local("/static/images/pois/missing.jpg") is None
    assert media.fetch("http://upload.wikimedia.org/a.jpg") is None  # not https
    assert media.fetch("https://example.com/a.jpg") is None  # not Wikimedia
    assert media.fetch("https://upload.wikimedia.org/a.svg") is None  # not a photo


def test_a_broken_download_is_not_kept(tmp_path, monkeypatch):
    class Reply:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, n):
            yield b"<html>not a photo</html>"

    monkeypatch.setattr(media, "CACHE", tmp_path)
    monkeypatch.setattr(media.requests, "get", lambda *a, **k: Reply())
    assert media.fetch("https://upload.wikimedia.org/x/y.jpg") is None
    assert not list(tmp_path.iterdir())


# ----------------------------------------------------------------------------- rendering (FR-V2)
@needs_ffmpeg
@pytest.mark.parametrize("template_id", ["highlights", "day_by_day", "story"])
def test_each_template_renders_a_video_of_the_right_size_and_length(tmp_path, template_id):
    t = quick(storyboard.load_templates()[template_id])
    scenes = storyboard.build(
        t,
        title="Trip",
        cities=["Murree"],
        start=dt.date(2027, 1, 5),
        days=2,
        plan=plan([stop(1), stop(2, image="")], [stop(3)]),
        photo=lambda s: PHOTO if s.get("image") else None,
        city_photo=lambda c: (CITY, "Someone"),
    )
    out = tmp_path / "v.mp4"
    seen = []
    render.render(scenes, t, out, seen.append)
    size, seconds = probe(out)
    assert size == f"{t.style['width']}x{t.style['height']}"
    assert abs(seconds - storyboard.duration(scenes)) < 0.2
    assert 5_000 < out.stat().st_size < 3_000_000
    assert seen[-1] == 1.0 and seen == sorted(seen)
    assert not out.with_suffix(".part.mp4").exists()


@needs_ffmpeg
def test_a_missing_or_broken_photo_still_renders(tmp_path):
    t = quick(storyboard.load_templates()["story"], (320, 180))
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a jpeg")
    scenes = [storyboard.Scene("stop", 0.5, "A very long place name " * 4, "A line", image=broken)]
    render.render(scenes, t, tmp_path / "v.mp4")
    assert (tmp_path / "v.mp4").stat().st_size > 1000


def test_without_ffmpeg_the_error_is_plain(monkeypatch, tmp_path):
    monkeypatch.setattr(render, "ffmpeg_path", lambda: None)
    with pytest.raises(render.VideoError, match="FFmpeg is missing"):
        render.render([], storyboard.load_templates()["story"], tmp_path / "v.mp4")


def test_a_drawing_error_stops_ffmpeg_and_leaves_no_file(monkeypatch, tmp_path):
    if not render.ffmpeg_path():
        pytest.skip("FFmpeg is not available")
    t = quick(storyboard.load_templates()["story"], (320, 180))

    def boom(self, i):
        raise RuntimeError("drawing failed")

    monkeypatch.setattr(render.Shot, "frame", boom)
    with pytest.raises(RuntimeError):
        render.render([storyboard.Scene("title", 0.5, "T", "x")], t, tmp_path / "v.mp4")
    assert not list(tmp_path.glob("*.mp4"))


# ----------------------------------------------------------------------------- API (UC-18, UC-19)
@pytest.fixture
def videos(monkeypatch, tmp_path):
    """Renders inline, quickly, into a temporary folder."""
    small = {k: quick(t, (320, 568) if t.portrait else (320, 180)) for k, t in storyboard.load_templates().items()}
    monkeypatch.setattr(storyboard, "load_templates", lambda: small)
    monkeypatch.setattr(jobs, "video_dir", lambda: tmp_path)
    monkeypatch.setattr(jobs, "submit", jobs.run)
    return tmp_path


def make_plan(client, auth) -> dict:
    r = client.post(
        "/api/v1/itineraries/generate",
        headers=auth,
        json={
            "preferences": {
                "city": "lahore",
                "start_date": "2099-01-10",
                "days": 2,
                "budget": 500000,
                "group_type": "solo",
                "group_size": 1,
                "interests": ["history"],
            }
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["itineraries"][0]


def test_templates_say_how_long_this_plans_video_would_be(client, auth):
    it = make_plan(client, auth)
    r = client.get("/api/v1/video/templates", headers=auth)
    assert r.status_code == 200 and {t["id"] for t in r.json()} == {"highlights", "day_by_day", "story"}
    assert all(t["estimated_seconds"] is None for t in r.json())
    r = client.get(f"/api/v1/video/templates?itinerary_id={it['id']}", headers=auth)
    by_id = {t["id"]: t for t in r.json()}
    assert by_id["highlights"]["orientation"] == "portrait"
    assert 10 < by_id["highlights"]["estimated_seconds"] < by_id["story"]["estimated_seconds"]
    assert client.get("/api/v1/video/templates").status_code in (401, 403)


@needs_ffmpeg
def test_make_follow_and_download_a_video(client, auth, videos):
    it = make_plan(client, auth)
    r = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "day_by_day"})
    assert r.status_code == 202, r.text
    job = client.get(f"/api/v1/video/jobs/{r.json()['id']}", headers=auth).json()
    assert job["status"] == "done" and job["progress"] == 1.0, job
    assert job["template_name"] == "Day-by-day recap" and job["size_bytes"] > 1000 and job["duration_sec"] > 1
    stops = [i for d in it["plan"]["days"] for i in d["items"] if i["kind"] == "stop"]
    assert [c["poi_id"] for c in job["captions"]] == [s["id"] for s in stops]
    assert job["captions"][0]["text"].startswith(stops[0]["name"])
    url = job["download_url"]
    assert url.startswith("/api/v1/video/jobs/") and "key=" in url
    file = client.get(url)  # a link: no login header needed
    assert file.status_code == 200 and file.headers["content-type"] == "video/mp4"
    assert file.content[4:8] == b"ftyp"
    saved = client.get(url + "&download=true")
    assert "attachment" in saved.headers["content-disposition"] and ".mp4" in saved.headers["content-disposition"]
    estimates = client.get(f"/api/v1/video/templates?itinerary_id={it['id']}", headers=auth).json()
    assert next(t for t in estimates if t["id"] == "day_by_day")["estimated_seconds"] == round(job["duration_sec"])
    listed = client.get(f"/api/v1/itineraries/{it['id']}/videos", headers=auth).json()
    assert [v["id"] for v in listed] == [job["id"]]


@needs_ffmpeg
def test_a_video_link_is_only_for_its_own_video(client, auth, videos):
    it = make_plan(client, auth)
    a = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"}).json()
    b = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "highlights"}).json()
    a = client.get(f"/api/v1/video/jobs/{a['id']}", headers=auth).json()
    key = a["download_url"].split("key=")[1]
    assert client.get(f"/api/v1/video/jobs/{b['id']}/file?key={key}").status_code == 403
    assert client.get(f"/api/v1/video/jobs/{a['id']}/file?key=nonsense-key").status_code == 403
    assert client.get(f"/api/v1/video/jobs/{a['id']}/file").status_code == 422
    assert read_token(key) is None  # a video link never works as a login


def test_someone_elses_plan_or_video_is_not_found(client, auth, videos):
    it = make_plan(client, auth)
    r = client.post(
        "/api/v1/auth/register", json={"name": "Other", "email": "video-other@example.com", "password": "Secret@123"}
    )
    other = {"Authorization": f"Bearer {r.json()['token']}"}
    assert (
        client.post(f"/api/v1/itineraries/{it['id']}/video", headers=other, json={"template_id": "story"}).status_code
        == 404
    )
    assert client.get("/api/v1/video/jobs/nope", headers=other).status_code == 404


def test_an_unknown_template_is_refused(client, auth, videos):
    it = make_plan(client, auth)
    r = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "cinema"})
    assert r.status_code == 422 and "video styles" in r.json()["detail"]


def test_one_video_at_a_time_and_a_second_tap_is_the_same_video(client, auth, monkeypatch, videos):
    monkeypatch.setattr(jobs, "submit", lambda job_id: None)  # stays queued
    it = make_plan(client, auth)
    first = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"})
    again = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"})
    assert first.status_code == again.status_code == 202 and first.json()["id"] == again.json()["id"]
    other = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "highlights"})
    assert other.status_code == 409 and "still being made" in other.json()["detail"]
    assert first.json()["status"] == "queued" and first.json()["download_url"] is None


def test_a_failed_render_says_why(client, auth, monkeypatch, videos):
    def broken(*a, **k):
        raise render.VideoError("The video could not be encoded: disk full")

    monkeypatch.setattr(render, "render", broken)
    it = make_plan(client, auth)
    r = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"})
    job = client.get(f"/api/v1/video/jobs/{r.json()['id']}", headers=auth).json()
    assert job["status"] == "failed" and "disk full" in job["error"] and job["download_url"] is None
    # a failed video does not block the next one
    monkeypatch.setattr(render, "render", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bug")))
    r = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"})
    job = client.get(f"/api/v1/video/jobs/{r.json()['id']}", headers=auth).json()
    assert job["status"] == "failed" and job["error"] == jobs.FAILED  # no internal detail shown


def test_without_ffmpeg_the_server_says_so(client, auth, monkeypatch, videos):
    monkeypatch.setattr(render, "ffmpeg_path", lambda: None)
    it = make_plan(client, auth)
    r = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"})
    assert r.status_code == 503 and "not set up" in r.json()["detail"]


def test_unfinished_jobs_are_marked_after_a_restart(client, auth, monkeypatch, videos):
    monkeypatch.setattr(jobs, "submit", lambda job_id: None)
    it = make_plan(client, auth)
    r = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"})
    jobs.recover()
    job = client.get(f"/api/v1/video/jobs/{r.json()['id']}", headers=auth).json()
    assert job["status"] == "failed" and "restarted" in job["error"]


@needs_ffmpeg
def test_only_the_newest_videos_are_kept(client, auth, monkeypatch, videos):
    keep_one = jobs.get_settings().model_copy(update={"video_keep_per_user": 1})
    monkeypatch.setattr(jobs, "get_settings", lambda: keep_one)
    it = make_plan(client, auth)
    first = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"}).json()
    second = client.post(f"/api/v1/itineraries/{it['id']}/video", headers=auth, json={"template_id": "story"}).json()
    old = client.get(f"/api/v1/video/jobs/{first['id']}", headers=auth).json()
    new = client.get(f"/api/v1/video/jobs/{second['id']}", headers=auth).json()
    assert old["status"] == "expired" and old["download_url"] is None
    assert new["status"] == "done"
    assert [p.name for p in videos.glob("*.mp4")] == [f"{second['id']}.mp4"]
