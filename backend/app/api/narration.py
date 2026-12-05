"""Narration at itinerary stops (Iteration 3, UC-16/UC-17).

GET /narration/personas               the narrator personas (FR-8.2)
GET /stops/{place_id}/narration       narration for a stop in a persona (report Table 5.2)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Poi, User
from app.db.session import get_db
from app.narration.personas import DEFAULT_PERSONA, PERSONAS, get_persona
from app.narration.service import stop_narration
from app.schemas.narration import NarrationResponse, PersonaOut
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
