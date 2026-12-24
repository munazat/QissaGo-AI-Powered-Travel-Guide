"""Travel videos of a plan: pick a template, start a job, follow it, download the file (UC-18, UC-19)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.db.models import Itinerary, User, VideoJob
from app.db.session import get_db
from app.schemas.video import VideoCaptionOut, VideoJobOut, VideoStart, VideoTemplateOut
from app.video import jobs, render, storyboard

router = APIRouter(tags=["video"])


def _estimate(t: storyboard.Template, plan: dict) -> float | None:
    """The length the video of this plan will have: the same storyboard, without loading photos."""
    try:
        scenes = storyboard.build(
            t,
            title="",
            cities=[],
            start=dt.date.today(),
            days=max(1, len(plan.get("days", []))),
            plan=plan,
            photo=lambda s: Path(s["image"]) if s.get("image") else None,
            city_photo=lambda c: (Path(c), "credit"),
        )
    except ValueError:
        return None
    return round(storyboard.duration(scenes))


def _template_out(t: storyboard.Template, plan: dict | None = None) -> VideoTemplateOut:
    return VideoTemplateOut(
        id=t.id,
        name=t.name,
        description=t.description,
        orientation="portrait" if t.portrait else "landscape",
        seconds_per_stop=t.pacing["stop_seconds"],
        max_stops=int(t.pacing["max_stops"]),
        estimated_seconds=_estimate(t, plan) if plan is not None else None,
    )


def _owned_plan(db: Session, itinerary_id: str, user: User) -> Itinerary:
    it = db.get(Itinerary, itinerary_id)
    if not it or it.user_id != user.id:
        raise HTTPException(404, "Itinerary not found")
    return it


def _owned_job(db: Session, job_id: str, user: User) -> VideoJob:
    job = db.get(VideoJob, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(404, "Video not found")
    return job


def _out(job: VideoJob, request: Request) -> VideoJobOut:
    template = storyboard.load_templates().get(job.template_id)
    url = None
    if job.status == "done":
        # relative, so it is right behind any proxy; the app puts its server in front
        url = f"{request.app.url_path_for('video_file', job_id=job.id)}?key={jobs.link_token(job.id)}"
    return VideoJobOut(
        id=job.id,
        itinerary_id=job.itinerary_id,
        template_id=job.template_id,
        template_name=template.name if template else job.template_id,
        status=job.status,
        progress=job.progress,
        error=job.error,
        duration_sec=job.duration_sec,
        size_bytes=job.size_bytes,
        created_at=job.created_at,
        finished_at=job.finished_at,
        download_url=url,
        captions=[
            VideoCaptionOut(poi_id=c.poi_id, text=c.caption_text, start_sec=c.start_sec, end_sec=c.end_sec)
            for c in job.captions
        ],
    )


@router.get("/video/templates", response_model=list[VideoTemplateOut])
def templates(
    itinerary_id: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[VideoTemplateOut]:
    """The video styles; with itinerary_id, each says how long that plan's video would be."""
    plan = _owned_plan(db, itinerary_id, user).plan if itinerary_id else None
    return [_template_out(t, plan) for t in storyboard.load_templates().values()]


@router.post("/itineraries/{itinerary_id}/video", response_model=VideoJobOut, status_code=202)
def start(
    itinerary_id: str,
    body: VideoStart,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> VideoJobOut:
    it = _owned_plan(db, itinerary_id, user)
    if body.template_id not in storyboard.load_templates():
        raise HTTPException(422, "Choose one of the video styles.")
    if not storyboard.plan_stops(it.plan):
        raise HTTPException(400, "This plan has no places to put in a video yet.")
    if not render.ffmpeg_path():
        raise HTTPException(503, "Video making is not set up on this server yet.")
    busy = db.scalars(select(VideoJob).where(VideoJob.user_id == user.id, VideoJob.status.in_(jobs.ACTIVE))).first()
    if busy:
        if busy.itinerary_id == it.id and busy.template_id == body.template_id:
            return _out(busy, request)  # a second tap on the same button
        raise HTTPException(409, "Another video of yours is still being made. Wait for it to finish, then try again.")
    job = VideoJob(itinerary_id=it.id, user_id=user.id, template_id=body.template_id)
    db.add(job)
    db.commit()
    jobs.submit(job.id)
    db.refresh(job)
    return _out(job, request)


@router.get("/itineraries/{itinerary_id}/videos", response_model=list[VideoJobOut])
def of_plan(
    itinerary_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[VideoJobOut]:
    it = _owned_plan(db, itinerary_id, user)
    rows = db.scalars(
        select(VideoJob)
        .where(VideoJob.itinerary_id == it.id, VideoJob.user_id == user.id)
        .order_by(VideoJob.created_at.desc())
        .limit(10)
    ).all()
    return [_out(j, request) for j in rows]


@router.get("/video/jobs/{job_id}", response_model=VideoJobOut)
def job_status(
    job_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> VideoJobOut:
    return _out(_owned_job(db, job_id, user), request)


@router.get("/video/jobs/{job_id}/file", name="video_file")
def video_file(
    job_id: str,
    key: str = Query(min_length=10),
    download: bool = False,
    db: Session = Depends(get_db),
) -> FileResponse:
    """The MP4. Opened from a link (a player or the browser), so it needs the job's signed key, not a login."""
    if jobs.read_link(key) != job_id:
        raise HTTPException(403, "This video link has expired. Open the video again in the app.")
    job = db.get(VideoJob, job_id)
    if not job or job.status != "done" or not job.output_path or not Path(job.output_path).is_file():
        raise HTTPException(404, "This video is no longer available. Make it again in the app.")
    it = db.get(Itinerary, job.itinerary_id)
    name = f"QissaGo-{(it.title if it else 'trip').replace(' ', '-')}-{job.template_id}.mp4"
    return FileResponse(
        job.output_path,
        media_type="video/mp4",
        filename=name if download else None,
        content_disposition_type="attachment" if download else "inline",
    )
