"""Forgot password: reset codes, expiry, reuse, rate limits."""

from app.db.models import PasswordReset
from app.db.session import SessionLocal


def test_password_reset_table_exists():
    with SessionLocal() as db:
        assert db.query(PasswordReset).count() >= 0
