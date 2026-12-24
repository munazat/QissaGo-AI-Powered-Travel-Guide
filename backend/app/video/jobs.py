"""Travel videos are made in the background, one at a time, and tracked in video_jobs.

The API answers at once with a queued job; a single worker thread renders the videos in
order, so a slow render never blocks the API and two renders never fight for the CPU.
The app polls the job for its progress and downloads the file when it is done.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR, get_settings
from app.db.models import Itinerary, VideoCaption, VideoJob
from app.db.session import SessionLocal
from app.services.catalog import load_catalog

from . import media, render, storyboard

log = logging.getLogger(__name__)
ACTIVE = ("queued", "rendering")
INTERRUPTED = "The server restarted while this video was being made. Please start it again."
FAILED = "Something went wrong while making the video. Please try again."
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video")


def video_dir() -> Path:
    configured = get_settings().video_dir
    return Path(configured) if configured else BACKEND_DIR / "media" / "videos"


def submit(job_id: str) -> None:
    _worker.submit(run, job_id)


def recover() -> None:
    """At start-up: a job the last run left unfinished will never finish, so say so."""
    try:
        with SessionLocal() as db:
            for job in db.scalars(select(VideoJob).where(VideoJob.status.in_(ACTIVE))):
                job.status, job.error = "failed", INTERRUPTED
                job.finished_at = dt.datetime.now(dt.timezone.utc)
            db.commit()
    except Exception:  # never stop the API over this
        log.exception("could not tidy unfinished video jobs")


def _scenes(db: Session, it: Itinerary, t: storyboard.Template) -> list[storyboard.Scene]:
    cities = load_catalog(db).cities
    order: list[str] = []
    for day in it.plan.get("days", []):
        for item in day.get("items", []):
            city = item.get("city_id")
            if item.get("kind") == "stop" and city in cities and city not in order:
                order.append(city)
    return storyboard.build(
        t,
        title=it.title,
        cities=[cities[c]["name"] for c in order or [it.city_id] if c in cities],
        start=it.start_date,
        days=it.days,
        plan=it.plan,
        photo=media.stop_photo,
        city_photo=lambda c: media.city_photo(cities, c),
        city_names={k: v["name"] for k, v in cities.items()},
    )


def _caption(scene: storyboard.Scene) -> str:
    return " — ".join(x for x in (scene.heading, scene.line) if x)[:400]


def run(job_id: str) -> None:
    """Makes one video. Every outcome is written to the job, so the app always learns it."""
    with SessionLocal() as db:
        job = db.get(VideoJob, job_id)
        if not job or job.status != "queued":
            return
        try:
            it = db.get(Itinerary, job.itinerary_id)
            template = storyboard.load_templates().get(job.template_id)
            if not it or not template:
                raise ValueError("This plan or video style no longer exists.")
            scenes = _scenes(db, it, template)
            job.captions = [
                VideoCaption(poi_id=s.poi_id, caption_text=_caption(s), start_sec=start, end_sec=end)
                for s, start, end in storyboard.timeline(scenes)
                if s.kind == "stop"
            ]
            job.status, job.progress = "rendering", 0.0
            db.commit()

            last = [0.0]

            def progress(share: float) -> None:
                if time.monotonic() - last[0] >= 1.0 or share >= 1.0:
                    last[0] = time.monotonic()
                    job.progress = round(share, 3)
                    db.commit()

            out = video_dir() / f"{job.id}.mp4"
            render.render(scenes, template, out, progress)
            job.status, job.progress = "done", 1.0
            job.output_path = str(out)
            job.size_bytes = out.stat().st_size
            job.duration_sec = storyboard.duration(scenes)
        except (ValueError, render.VideoError) as e:
            db.rollback()
            job = db.get(VideoJob, job_id)
            job.status, job.error = "failed", str(e)[:500]
        except Exception:
            log.exception("video %s failed", job_id)
            db.rollback()
            job = db.get(VideoJob, job_id)
            job.status, job.error = "failed", FAILED
        job.finished_at = dt.datetime.now(dt.timezone.utc)
        db.commit()
        if job.status == "done":
            prune(db, job.user_id)


def prune(db: Session, user_id: int) -> None:
    """Keeps a user's newest videos; older files are deleted and their jobs say so."""
    keep = get_settings().video_keep_per_user
    done = db.scalars(
        select(VideoJob)
        .where(VideoJob.user_id == user_id, VideoJob.status == "done")
        .order_by(VideoJob.created_at.desc())
    ).all()
    for old in done[keep:]:
        if old.output_path:
            Path(old.output_path).unlink(missing_ok=True)
        old.status, old.output_path, old.error = "expired", "", "This video was replaced by newer ones. Make it again."
    db.commit()


def link_token(job_id: str) -> str:
    s = get_settings()
    exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=s.video_link_minutes)
    return jwt.encode({"video": job_id, "exp": exp}, s.jwt_secret, algorithm="HS256")


def read_link(token: str) -> str | None:
    try:
        return str(jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])["video"])
    except (jwt.PyJWTError, KeyError):
        return None
