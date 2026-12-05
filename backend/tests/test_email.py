"""Reset code email: SMTP, dev-mode logging, failures."""

import smtplib

import pytest

from app.core.config import get_settings
from app.services import email


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()
    for k, v in {"smtp_host": "", "smtp_user": "", "smtp_password": "", "smtp_from": "", "app_env": "dev"}.items():
        monkeypatch.setattr(s, k, v)
    return s


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        self.user = user

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def test_dev_mode_logs_code_without_smtp(settings, caplog):
    assert email.send_reset_code("a@example.com", "123456") is True
    assert "123456" in caplog.text


def test_prod_without_smtp_does_not_log_code(settings, caplog, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "prod")
    assert email.send_reset_code("a@example.com", "123456") is False
    assert "123456" not in caplog.text


def test_sends_over_smtp(settings, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_user", "me@example.com")
    monkeypatch.setattr(email.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    assert email.send_reset_code("a@example.com", "654321") is True
    msg = FakeSMTP.sent[0]
    assert msg["To"] == "a@example.com"
    assert "654321" in msg.get_content()


def test_smtp_failure_returns_false(settings, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")

    def broken(*a, **k):
        raise smtplib.SMTPConnectError(421, "down")

    monkeypatch.setattr(email.smtplib, "SMTP", broken)
    assert email.send_reset_code("a@example.com", "111111") is False


def test_send_test_email_script(settings, monkeypatch, capsys):
    from scripts import send_test_email

    monkeypatch.setattr(send_test_email.sys, "argv", ["x"])
    assert send_test_email.main() == 2
    monkeypatch.setattr(send_test_email.sys, "argv", ["x", "a@example.com"])
    assert send_test_email.main() == 1  # SMTP not set
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_user", "me@example.com")
    monkeypatch.setattr(email.smtplib, "SMTP", FakeSMTP)
    assert send_test_email.main() == 0
    assert "Sent" in capsys.readouterr().out
