"""Sends a test reset email to check the SMTP settings in .env.

Usage (from backend/): python -m scripts.send_test_email you@example.com
"""

from __future__ import annotations

import sys

from app.core.config import get_settings
from app.services.email import send_reset_code


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python -m scripts.send_test_email you@example.com")
        return 2
    if not get_settings().smtp_host or not get_settings().smtp_user:
        print("SMTP_HOST and SMTP_USER are not set in backend/.env")
        return 1
    ok = send_reset_code(sys.argv[1], "123456")
    print("Sent. Check the inbox (and spam)." if ok else "Failed. Check SMTP_USER and SMTP_PASSWORD.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
