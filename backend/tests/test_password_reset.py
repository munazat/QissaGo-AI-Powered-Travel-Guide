"""Forgot password: reset codes, expiry, reuse, rate limits."""

import datetime as dt

import pytest

from app.api import password_reset
from app.db.models import PasswordReset
from app.db.session import SessionLocal

API = "/api/v1/auth"


@pytest.fixture
def sent(monkeypatch):
    """Captures emailed codes instead of sending them."""
    codes: dict[str, str] = {}
    monkeypatch.setattr(password_reset.mailer, "send_reset_code", lambda to, code: codes.__setitem__(to, code) or True)
    password_reset._hits.clear()
    yield codes
    password_reset._hits.clear()


@pytest.fixture
def user(client, request):
    email = f"reset.{abs(hash(request.node.name))}@example.com"
    client.post(f"{API}/register", json={"name": "Reset Me", "email": email, "password": "OldPass@1"})
    return email


def forgot(client, email):
    return client.post(f"{API}/forgot-password", json={"email": email})


def reset(client, email, code, pw="NewPass@123"):
    return client.post(f"{API}/reset-password", json={"email": email, "code": code, "new_password": pw})


def test_password_reset_table_exists():
    with SessionLocal() as db:
        assert db.query(PasswordReset).count() >= 0


def test_full_reset_flow(client, sent, user):
    r = forgot(client, user)
    assert r.status_code == 202
    code = sent[user]
    assert len(code) == 6 and code.isdigit()
    assert reset(client, user, code).status_code == 200
    assert client.post(f"{API}/login", json={"email": user, "password": "OldPass@1"}).status_code == 401
    assert client.post(f"{API}/login", json={"email": user, "password": "NewPass@123"}).status_code == 200


def test_code_is_stored_hashed(client, sent, user):
    forgot(client, user)
    with SessionLocal() as db:
        row = db.query(PasswordReset).order_by(PasswordReset.id.desc()).first()
    assert sent[user] not in row.code_hash


def test_unknown_email_gets_same_answer(client, sent, user):
    known = forgot(client, user)
    unknown = forgot(client, "nobody@example.com")
    assert unknown.status_code == known.status_code == 202
    assert unknown.json() == known.json()
    assert "nobody@example.com" not in sent


def test_code_cannot_be_reused(client, sent, user):
    forgot(client, user)
    code = sent[user]
    assert reset(client, user, code).status_code == 200
    assert reset(client, user, code, "Another@123").status_code == 400


def test_expired_code(client, sent, user):
    forgot(client, user)
    with SessionLocal() as db:
        row = db.query(PasswordReset).order_by(PasswordReset.id.desc()).first()
        row.expires_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)
        db.commit()
    r = reset(client, user, sent[user])
    assert r.status_code == 400
    assert "expired" in r.json()["detail"].lower()


def test_code_expires_in_15_minutes(client, sent, user):
    forgot(client, user)
    with SessionLocal() as db:
        row = db.query(PasswordReset).order_by(PasswordReset.id.desc()).first()
    left = row.expires_at - dt.datetime.now(dt.timezone.utc)
    assert dt.timedelta(minutes=14) < left <= dt.timedelta(minutes=15)


def test_new_request_cancels_old_code(client, sent, user):
    forgot(client, user)
    old = sent[user]
    forgot(client, user)
    if sent[user] != old:
        assert reset(client, user, old).status_code == 400
    assert reset(client, user, sent[user]).status_code == 200


def test_wrong_code_and_attempt_limit(client, sent, user):
    forgot(client, user)
    code = sent[user]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(password_reset.MAX_ATTEMPTS):
        assert reset(client, user, wrong).status_code == 400
    # locked after too many wrong tries, even with the right code
    assert reset(client, user, code).status_code == 400


def test_unknown_email_reset_fails(client, sent):
    assert reset(client, "ghost@example.com", "123456").status_code == 400


@pytest.mark.parametrize("pw", ["Sh@rt1", "lowercase@123", "UPPERCASE@123", "NoNumber@abc", "NoSpecial123"])
def test_weak_password_rejected(client, sent, user, pw):
    forgot(client, user)
    assert reset(client, user, sent[user], pw).status_code == 422


@pytest.mark.parametrize(
    "body",
    [{}, {"email": ""}, {"email": "not-an-email"}],
)
def test_forgot_empty_or_bad_email(client, sent, body):
    assert client.post(f"{API}/forgot-password", json=body).status_code == 422


@pytest.mark.parametrize("code", ["", "12345", "abcdef", "1234567"])
def test_reset_bad_code_format(client, sent, user, code):
    assert reset(client, user, code).status_code == 422


def test_rate_limit_per_email(client, sent, user):
    for _ in range(password_reset.LIMITS["email"]):
        assert forgot(client, user).status_code == 202
    assert forgot(client, user).status_code == 429


def test_rate_limit_per_ip(client, sent):
    for i in range(password_reset.LIMITS["ip"]):
        assert forgot(client, f"x{i}@example.com").status_code == 202
    assert forgot(client, "one.more@example.com").status_code == 429


@pytest.mark.parametrize(
    "pw,ok",
    [
        ("Strong@123", True),
        ("Short@1", False),
        ("nouppercase@1", False),
        ("NOLOWERCASE@1", False),
        ("NoNumber@abc", False),
        ("NoSpecial123", False),
    ],
)
def test_signup_password_rules(client, pw, ok, request):
    email = f"signup.{abs(hash(request.node.name))}@example.com"
    r = client.post(f"{API}/register", json={"name": "New User", "email": email, "password": pw})
    assert r.status_code == (201 if ok else 422)
