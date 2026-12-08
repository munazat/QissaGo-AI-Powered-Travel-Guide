"""Chatbot endpoints. Every message and the current preferences are saved in PostgreSQL."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agents.intake.conversation import Turn, greeting, handle_turn, wants_new_plan
from app.db.models import ChatMessage, ChatSession, Itinerary, User
from app.db.session import get_db
from app.schemas.api import ChatHistoryItem, ChatIn, ChatMessageOut, ChatSessionOut, ChatStartIn, ChatTurnOut
from app.schemas.preferences import TripPreferences
from app.services.catalog import Catalog
from app.services.llm import LLM

from .deps import catalog, current_user, llm

router = APIRouter(prefix="/chat", tags=["chat"])
KEEP_CHATS = 5  # chats kept per account; the oldest is deleted when a sixth starts


def _session(db: Session, session_id: str, user: User) -> ChatSession:
    s = db.get(ChatSession, session_id)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Chat not found")
    return s


def _trim(db: Session, user: User) -> None:
    """Keeps the last KEEP_CHATS chats. Plans from a deleted chat stay when saved, else go too."""
    rows = (
        db.query(ChatSession)
        .filter(ChatSession.user_id == user.id)
        .order_by(ChatSession.created_at.desc(), ChatSession.id)
        .all()
    )
    for old in rows[KEEP_CHATS:]:
        for it in db.query(Itinerary).filter(Itinerary.session_id == old.id).all():
            if it.saved:
                it.session_id = None
            else:
                db.delete(it)
        db.delete(old)


def _new_session(db: Session, user: User, turn: Turn) -> ChatSession:
    s = ChatSession(user_id=user.id, preferences=turn.preferences.model_dump(mode="json"), awaiting=turn.awaiting)
    s.messages.append(ChatMessage(role="bot", content=turn.reply))
    db.add(s)
    db.flush()
    _trim(db, user)
    return s


def _turn_out(s: ChatSession, turn: Turn, new_chat: bool = False) -> ChatTurnOut:
    return ChatTurnOut(
        session_id=s.id,
        reply=turn.reply,
        suggestions=turn.suggestions,
        awaiting=turn.awaiting,
        missing=turn.preferences.missing(),
        ready=turn.ready,
        action=turn.action,
        preferences=turn.preferences,
        new_chat=new_chat,
    )


@router.get("/sessions", response_model=list[ChatHistoryItem])
def history(user: User = Depends(current_user), db: Session = Depends(get_db), cat: Catalog = Depends(catalog)):
    """The last chats, newest first, with the city and start date for the history drawer."""
    rows = (
        db.query(ChatSession)
        .filter(ChatSession.user_id == user.id)
        .order_by(ChatSession.created_at.desc(), ChatSession.id)
        .limit(KEEP_CHATS)
        .all()
    )
    out = []
    for s in rows:
        prefs = TripPreferences(**s.preferences)
        city = cat.cities.get(prefs.city or "")
        out.append(
            ChatHistoryItem(
                session_id=s.id,
                city_id=prefs.city,
                city_name=city["name"] if city else "",
                start_date=prefs.start_date,
                status=s.status,
                created_at=s.created_at,
            )
        )
    return out


@router.post("/sessions", response_model=ChatTurnOut, status_code=201)
def start(
    body: ChatStartIn | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
) -> ChatTurnOut:
    """Starts a chat. The app sends the device location, when it has one, so the first message can use it."""
    body = body or ChatStartIn()
    turn = greeting(user.name, cat, body.current_lat, body.current_lon)
    s = _new_session(db, user, turn)
    db.commit()
    return _turn_out(s, turn)


@router.get("/sessions/{session_id}", response_model=ChatSessionOut)
def get_session(session_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> ChatSessionOut:
    from .itineraries import _city_name, batch_options  # here to avoid a circular import

    s = _session(db, session_id, user)
    prefs = TripPreferences(**s.preferences)
    rows = (
        db.query(Itinerary)
        .filter(Itinerary.session_id == s.id, Itinerary.user_id == user.id)
        .order_by(Itinerary.created_at.desc())
        .all()
    )
    latest = [r for r in rows if r.batch_id == rows[0].batch_id] if rows else []
    plans = batch_options(latest, lambda row: row.plan.get("trip_city_name") or _city_name(db, row.city_id))
    return ChatSessionOut(
        session_id=s.id,
        reply=s.messages[-1].content if s.messages else "",
        suggestions=[],
        awaiting=s.awaiting,
        missing=prefs.missing(),
        ready=s.status in ("ready", "planned"),
        preferences=prefs,
        messages=[ChatMessageOut(role=m.role, content=m.content, created_at=m.created_at) for m in s.messages],
        plans=plans,
    )


@router.post("/sessions/{session_id}/messages", response_model=ChatTurnOut)
def send(
    session_id: str,
    body: ChatIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cat: Catalog = Depends(catalog),
    model: LLM = Depends(llm),
) -> ChatTurnOut:
    if not (body.text and body.text.strip()) and not body.patch:
        raise HTTPException(400, "Send a message or a choice")
    s = _session(db, session_id, user)
    new_chat = False
    if s.status == "planned" and wants_new_plan(body.text):
        # "I want a new plan for Hunza" after a plan: a fresh chat, keeping the device location
        old = TripPreferences(**s.preferences)
        hello = greeting(user.name, cat, old.current_lat, old.current_lon)
        s, new_chat = _new_session(db, user, hello), True
    patch = body.patch.model_dump(exclude_none=True) if body.patch else None
    turn = handle_turn(
        TripPreferences(**s.preferences), s.awaiting, cat, dt.date.today(), model, text=body.text, patch=patch
    )
    if body.text and body.text.strip():
        s.messages.append(
            ChatMessage(
                role="user", content=body.text.strip(), extracted={k: str(v) for k, v in turn.extracted.items()}
            )
        )
    s.messages.append(ChatMessage(role="bot", content=turn.reply))
    s.preferences = turn.preferences.model_dump(mode="json")
    s.awaiting = turn.awaiting
    s.status = "ready" if turn.ready else "collecting"
    db.commit()
    return _turn_out(s, turn, new_chat)
