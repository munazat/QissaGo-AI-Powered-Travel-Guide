"""Forgot password: email a one-time code, then set a new password with it."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import PasswordReset, User
from app.db.session import get_db
from app.schemas.api import ForgotIn, MessageOut, ResetIn
from app.services import email as mailer

router = APIRouter(prefix="/auth", tags=["auth"])

CODE_MINUTES = 15
MAX_ATTEMPTS = 5
WINDOW_S = 15 * 60
LIMITS = {"email": 3, "ip": 10}  # requests per window
SENT = "If this email has an account, a reset code has been sent."
_hits: dict[str, list[float]] = {}


def _too_many(key: str, limit: int) -> bool:
    now = time.monotonic()
    recent = [t for t in _hits.get(key, []) if now - t < WINDOW_S]
    _hits[key] = recent
    if len(recent) >= limit:
        return True
    recent.append(now)
    return False


def _hash(code: str) -> str:
    return hmac.new(get_settings().jwt_secret.encode(), code.encode(), hashlib.sha256).hexdigest()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@router.post("/forgot-password", response_model=MessageOut, status_code=status.HTTP_202_ACCEPTED)
def forgot_password(body: ForgotIn, request: Request, db: Session = Depends(get_db)) -> MessageOut:
    email = body.email.lower()
    ip = request.client.host if request.client else "unknown"
    if _too_many(f"ip:{ip}", LIMITS["ip"]) or _too_many(f"email:{email}", LIMITS["email"]):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Try again later.")

    user = db.query(User).filter(User.email == email).first()
    if user:
        # only the newest code works
        db.query(PasswordReset).filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)).update(
            {"used_at": _now()}
        )
        code = f"{secrets.randbelow(1_000_000):06d}"
        db.add(
            PasswordReset(
                user_id=user.id, code_hash=_hash(code), expires_at=_now() + dt.timedelta(minutes=CODE_MINUTES)
            )
        )
        db.commit()
        mailer.send_reset_code(user.email, code)
    # same answer for unknown emails, so accounts cannot be discovered
    return MessageOut(detail=SENT)


@router.post("/reset-password", response_model=MessageOut)
def reset_password(body: ResetIn, db: Session = Depends(get_db)) -> MessageOut:
    bad = HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid code")
    user = db.query(User).filter(User.email == body.email.lower()).first()
    if not user:
        raise bad
    reset = (
        db.query(PasswordReset)
        .filter(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
        .order_by(PasswordReset.id.desc())
        .first()
    )
    if not reset or reset.attempts >= MAX_ATTEMPTS:
        raise bad
    if reset.expires_at < _now():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code expired. Ask for a new one.")
    if not hmac.compare_digest(reset.code_hash, _hash(body.code)):
        reset.attempts += 1
        db.commit()
        raise bad

    user.password_hash = hash_password(body.new_password)
    reset.used_at = _now()
    db.commit()
    return MessageOut(detail="Password updated")
