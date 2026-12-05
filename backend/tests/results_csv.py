"""Pytest plugin: saves every run to test_results/ as CSV."""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "test_results"
_rows: list[dict] = []


def pytest_runtest_logreport(report):
    # one row per test: failures in setup/teardown count too
    if report.when == "call" or (report.when == "setup" and not report.passed):
        status = "skipped" if report.skipped else report.outcome
        if report.when == "setup" and report.failed:
            status = "error"
        path, _, name = report.nodeid.partition("::")
        _rows.append(
            {"test": name, "module": Path(path).stem, "status": status, "duration_s": round(report.duration, 3)}
        )


def pytest_sessionfinish(session, exitstatus):
    if not _rows:
        return
    OUT.mkdir(exist_ok=True)
    with open(OUT / "backend_results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["test", "module", "status", "duration_s"])
        w.writeheader()
        w.writerows(_rows)
    counts = {s: sum(r["status"] == s for r in _rows) for s in ("passed", "failed", "error", "skipped")}
    summary = {
        "run_at": dt.datetime.now().isoformat(timespec="seconds"),
        "total": len(_rows),
        **counts,
        "duration_s": round(sum(r["duration_s"] for r in _rows), 2),
    }
    with open(OUT / "backend_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary))
        w.writeheader()
        w.writerow(summary)
