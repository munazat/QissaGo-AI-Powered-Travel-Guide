"""Narration at itinerary stops (Iteration 3, UC-16/UC-17).

GET /narration/personas               the narrator personas (FR-8.2)
GET /stops/{place_id}/narration       narration for a stop in a persona (report Table 5.2)
POST /stops/{place_id}/questions      answer a question about a stop from its sources (FR-Q1, UC-17)
GET /stops/{place_id}/questions       the traveller's earlier questions about the stop
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Poi, StopQuestion, User
from app.db.session import get_db
from app.heritage.catalog import load_catalog
from app.narration.personas import DEFAULT_PERSONA, PERSONAS, get_persona
from app.narration.questions import answer_question
from app.narration.service import stop_narration
from app.schemas.narration import NarrationResponse, PersonaOut, QuestionAnswer, QuestionBody
from app.services.llm import LLM

from .deps import current_user, llm

router = APIRouter(tags=["narration"])


@router.get("/narration/personas", response_model=list[PersonaOut])
def personas(_: User = Depends(current_user)) -> list[dict]:
    return [p.to_dict() for p in PERSONAS.values()]


@router.get("/stops/{place_id}/narration", response_model=NarrationResponse)
def narration(
    place_id: str,
    persona: str = Query(DEFAULT_PERSONA, max_length=40),
    refresh: bool = False,
    _: User = Depends(current_user),
    db: Session = Depends(get_db),
    model: LLM = Depends(llm),
) -> dict:
    poi = db.get(Poi, place_id)
    if poi is None:
        raise HTTPException(404, "Place not found")
    chosen = get_persona(persona)
    if chosen is None:
        raise HTTPException(422, f"Unknown persona. Choose one of: {', '.join(PERSONAS)}")
    return stop_narration(db, poi, chosen, model, refresh=refresh, timeout=get_settings().narration_timeout_seconds)


def _stop(db: Session, place_id: str) -> Poi:
    """A QissaGo place, by its own id or by the id of the trail place that tells its story."""
    poi = db.get(Poi, place_id)
    if poi is None and (trail := load_catalog().places.get(place_id)) and trail.poi_id:
        poi = db.get(Poi, trail.poi_id)
    if poi is None:
        raise HTTPException(404, "Place not found")
    return poi


def _place(poi: Poi) -> dict:
    keys = ("id", "name", "description", "wiki_title", "wiki_url", "open_time", "close_time", "cost_pp")
    keys += ("cost_foreign", "visit_minutes", "best_time", "outdoor", "access", "checked_on")
    return {**{key: getattr(poi, key) for key in keys}, "city": poi.city.name if poi.city else ""}


@router.post("/stops/{place_id}/questions", response_model=QuestionAnswer)
def ask(
    place_id: str,
    body: QuestionBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    model: LLM = Depends(llm),
) -> dict:
    poi = _stop(db, place_id)
    question = " ".join(body.question.split())
    if len(question) < 2:
        raise HTTPException(422, "Type a question about this place.")
    started = time.perf_counter()
    found = answer_question(question, _place(poi), model, timeout=get_settings().narration_timeout_seconds)
    evidence = [{"text": p.text, "title": p.title, "url": p.url} for p in found.evidence]
    row = StopQuestion(
        user_id=user.id,
        poi_id=poi.id,
        question=question,
        answer=found.text,
        status=found.status,
        generated_by=found.generated_by,
        evidence=evidence,
    )
    db.add(row)
    db.commit()
    return {
        "place_id": poi.id,
        "place_name": poi.name,
        "question": question,
        "status": found.status,
        "answer": found.text,
        "kind": found.kind,
        "generated_by": found.generated_by,
        "evidence": evidence,
        "suggestions": found.suggestions,
        "licence": "CC BY-SA 4.0" if any(e["url"] for e in evidence) else "",
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "asked_at": row.created_at,
    }


@router.get("/stops/{place_id}/questions", response_model=list[QuestionAnswer])
def asked(place_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    poi = _stop(db, place_id)
    rows = db.scalars(
        select(StopQuestion)
        .where(StopQuestion.user_id == user.id, StopQuestion.poi_id == poi.id)
        .order_by(StopQuestion.created_at.desc(), StopQuestion.id.desc())
        .limit(20)
    ).all()
    return [
        {
            "place_id": poi.id,
            "place_name": poi.name,
            "question": row.question,
            "status": row.status,
            "answer": row.answer,
            "kind": "source" if row.evidence else ("none" if row.status == "not_available" else "places_data"),
            "generated_by": row.generated_by,
            "evidence": row.evidence,
            "suggestions": [],
            "licence": "CC BY-SA 4.0" if any(e.get("url") for e in row.evidence) else "",
            "duration_ms": 0,
            "asked_at": row.created_at,
        }
        for row in reversed(rows)
    ]
