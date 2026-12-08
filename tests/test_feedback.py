"""Feedback round-trip, privacy, validation and migration proof."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.api.main import admin_dashboard, app
from src.auth.auth import create_session
from src.models.feedback import FeedbackRequest
from src.services.admin_dashboard import build_dashboard
from src.storage.database import migrate_feedback
from src.storage.feedback import create_feedback, unread_feedback
from src.storage.ownership import delete_user_data, export_user_data


@pytest.fixture
def feedback_client(fast_db, monkeypatch):
    import src.storage.database as database

    monkeypatch.setattr(
        database, "DB_PATH", Path(fast_db.conn.execute("PRAGMA database_list").fetchone()[2])
    )
    monkeypatch.setenv("FISHBOT_API_KEY", "feedback-test-key")
    uid = fast_db["users"].insert({"username": "feedback-tester"}).last_pk
    token = create_session(fast_db, uid)
    return TestClient(app), {"Authorization": f"Bearer {token}"}, uid


def test_feedback_round_trip(fast_db, feedback_client):
    client, headers, uid = feedback_client
    assert client.get("/admin/dashboard").status_code == 401
    assert client.get("/admin/dashboard", headers=headers).status_code == 401
    assert build_dashboard(fast_db)["unread_feedback"] == []
    payload = {"text": "  <script>Oops</script>  ", "page": "coach", "request_id": "req-123"}
    response = client.post("/feedback", json=payload, headers=headers)
    assert response.status_code == 201
    # The request tenancy tripwire only supports owner-scoped queries; the
    # operator dashboard intentionally aggregates across owners. Exercise its
    # route handler directly after checking HTTP access controls above.
    row = admin_dashboard()["unread_feedback"][0]
    assert row == {
        "id": response.json()["id"],
        "user_id": uid,
        "username": "feedback-tester",
        "text": "<script>Oops</script>",
        "page": "coach",
        "request_id": "req-123",
        "created_at": row["created_at"],
    }
    assert row["created_at"]
    fast_db.execute("UPDATE feedback SET read_at = datetime('now') WHERE id = ?", [row["id"]])
    fast_db.conn.commit()
    assert unread_feedback(fast_db) == []


def test_feedback_requires_authentication(fast_db, feedback_client):
    client, _, _ = feedback_client
    for headers in [{}, {"Authorization": "Bearer invalid"}]:
        assert (
            client.post(
                "/feedback", json={"text": "Oops", "page": "map"}, headers=headers
            ).status_code
            == 401
        )
    assert fast_db["feedback"].count == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"text": " ", "page": "map"},
        {"text": "x" * 4001, "page": "map"},
        {"text": "x", "page": " "},
        {"text": "x", "page": "x" * 101},
        {"text": "x", "page": "map", "request_id": "x" * 201},
        {"page": "map"},
    ],
)
def test_feedback_rejects_invalid_input(payload, fast_db, feedback_client):
    client, headers, _ = feedback_client
    with pytest.raises(ValidationError):
        FeedbackRequest(**payload)
    assert client.post("/feedback", json=payload, headers=headers).status_code == 422
    assert fast_db["feedback"].count == 0


def test_feedback_optional_request_and_authenticated_owner(fast_db, feedback_client):
    client, headers, uid = feedback_client
    response = client.post(
        "/feedback", json={"text": "Thanks", "page": "map", "user_id": 1}, headers=headers
    )
    assert response.status_code == 201
    row = unread_feedback(fast_db)[0]
    assert row["user_id"] == uid
    assert row["request_id"] is None


def test_feedback_migration_and_personal_data_lifecycle(fast_db):
    migrate_feedback(fast_db)
    create_feedback(fast_db, user_id=1, text="older", page="map")
    other = fast_db["users"].insert({"username": "other-feedback"}).last_pk
    create_feedback(fast_db, user_id=other, text="newer", page="coach")
    migrate_feedback(fast_db)
    assert [row["text"] for row in unread_feedback(fast_db)] == ["newer", "older"]
    exported = export_user_data(fast_db, other)
    assert exported["feedback"]["feedback"][0]["text"] == "newer"
    delete_user_data(fast_db, other, Path("/tmp/unused-feedback-photos"))
    assert [row["text"] for row in unread_feedback(fast_db)] == ["older"]
