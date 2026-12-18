"""Operator status against a seeded, disposable database and local JSON logs."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from typer.testing import CliRunner

from src.cli import main
from src.services.admin_dashboard import build_beta_status, count_recent_5xx


@pytest.mark.parametrize("readiness", ["ready", "not_ready"])
def test_beta_status_prints_all_metrics(fast_db, tmp_path, monkeypatch, readiness):
    now = datetime.now(UTC).replace(microsecond=0)
    recent = (now - timedelta(days=1)).isoformat()
    old = (now - timedelta(days=8)).isoformat()
    fast_db["users"].update(1, {"last_seen_at": recent})
    fast_db["users"].insert({"username": "tester"})
    for stamp in (recent, recent, old):
        fast_db["sessions"].insert({"user_id": 1, "created_at": stamp})
    for stamp, cost in ((recent, 1.25), (recent, None), (old, 99)):
        fast_db["llm_usage"].insert(
            {"ts": stamp, "caller": "test", "role": "chat", "model": "test", "est_usd": cost}
        )
    for read_at in (None, None, recent):
        fast_db["feedback"].insert(
            {"user_id": 1, "text": "test", "page": "map", "read_at": read_at}
        )
    fast_db["ingest_runs"].insert({"source": "recent-ingest", "started_at": recent, "status": "ok"})
    fast_db["ingest_runs"].insert({"source": "older-ingest", "started_at": old, "status": "ok"})
    fast_db.conn.commit()
    log_file = tmp_path / "api.jsonl"
    log_file.write_text(
        json.dumps(
            {
                "timestamp": now.isoformat(),
                "message": "http_request",
                "status": 503,
            }
        )
        + "\n"
    )
    monkeypatch.setattr(main, "get_db", lambda: fast_db)

    def ready(url, **kwargs):
        assert url == "http://127.0.0.1:8000/health/ready"
        return httpx.Response(200 if readiness == "ready" else 503, json={"status": readiness})

    monkeypatch.setattr(httpx, "get", ready)
    result = CliRunner().invoke(main.app, ["beta-status", "--log-file", str(log_file)])
    assert result.exit_code == 0, result.output
    for expected in (
        f"Readiness: {readiness}",
        "Users: 2",
        f"last seen {recent}",
        "tester: last seen never",
        "Sessions logged (7 days): 2",
        "$1.2500 (1 unpriced calls)",
        "Unread feedback: 2",
        "Last ingest run: #1 recent-ingest",
        "5xx log lines (1 day): 1",
    ):
        assert expected in result.output
    assert "older-ingest" not in result.output


def test_empty_status_and_unavailable_sources(fast_db, monkeypatch):
    assert build_beta_status(fast_db)["last_ingest_run"] is None
    monkeypatch.setattr(main, "get_db", lambda: fast_db)

    def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "get", offline)
    result = CliRunner().invoke(main.app, ["beta-status"])
    assert result.exit_code == 0, result.output
    for expected in (
        "Readiness: unavailable",
        "Sessions logged (7 days): 0",
        "$0.0000",
        "Unread feedback: 0",
        "Last ingest run: none",
        "5xx log lines (1 day): unavailable",
    ):
        assert expected in result.output


def test_recent_5xx_filters_lines_and_time_window(tmp_path):
    now = datetime(2026, 12, 18, tzinfo=UTC)
    path = tmp_path / "api.jsonl"
    records = [
        {"timestamp": stamp, "message": message, "status": status}
        for stamp, message, status in (
            ("2026-12-17T00:00:00+00:00", "http_request", 500),  # boundary
            ("2026-12-17T20:00:00-03:00", "http_request", 599),
            ("2026-12-16T23:59:59+00:00", "http_request", 503),
            ("2026-12-19T00:00:00+00:00", "http_request", 503),
            ("2026-12-17T12:00:00+00:00", "http_request", 200),
            ("2026-12-17T12:00:00+00:00", "unhandled_exception", 500),
            ("invalid", "http_request", 500),
            ("2026-12-17T12:00:00", "http_request", 500),
        )
    ]
    path.write_text("\n".join(map(json.dumps, records)) + "\nnot JSON\n[]\n")
    assert count_recent_5xx(path, now=now) == 2
    path.write_text("")
    assert count_recent_5xx(path, now=now) == 0


@pytest.mark.parametrize("kind", ["missing", "directory", "permission", "encoding"])
def test_unreadable_logs_are_unavailable(tmp_path, monkeypatch, kind):
    path = tmp_path / "logs"
    if kind == "directory":
        path.mkdir()
    elif kind == "permission":

        def denied(*args, **kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr(type(path), "open", denied)
    elif kind == "encoding":
        path.write_bytes(b"\xff")
    assert count_recent_5xx(path) is None
