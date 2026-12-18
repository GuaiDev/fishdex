"""The notice describes the built footprint without suppressing any records."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import app
from src.auth.auth import create_session
from src.services.coverage.notice import NOTICE, coach_notice, coverage_notice, detailed_bbox


@pytest.fixture
def footprint(db):
    # A small OSM ingest around Oakville; the scorer extends it by 30 km.
    for i, (lat, lng) in enumerate(((43.23, -80.0), (43.67, -79.4))):
        db["access_points"].insert(
            {
                "osm_id": str(i),
                "access_type": "road",
                "lat": lat,
                "lng": lng,
                "jurisdiction": "CA-ON",
            }
        )
    return db


@pytest.mark.parametrize("lat,lng,outside", [(45.42, -75.70, True), (43.45, -79.70, False)])
def test_point_and_coach_notice(footprint, lat, lng, outside):
    expected = NOTICE if outside else None
    assert coverage_notice(footprint, lat, lng) == expected
    assert (
        coach_notice(footprint, f"[The angler is looking at: Water (around {lat}, {lng}).]")
        == expected
    )
    assert coach_notice(footprint, f"What is near {lat}, {lng}?") == expected


def test_missing_access_is_not_worldwide_coverage(db):
    assert detailed_bbox(db) is None
    assert coverage_notice(db, 43.45, -79.7) == NOTICE


def test_footprint_follows_data_instead_of_a_tester_box(footprint):
    before = detailed_bbox(footprint)
    footprint.execute("UPDATE access_points SET lng = lng - 0.1")
    after = detailed_bbox(footprint)
    assert after[0] == pytest.approx(before[0] - 0.1)
    assert after[2] == pytest.approx(before[2] - 0.1)
    assert coverage_notice(footprint, before[1], before[0]) is None


@pytest.mark.parametrize("lat,lng,outside", [(45.42, -75.70, True), (43.45, -79.70, False)])
def test_map_and_chat_surface_notice(footprint, monkeypatch, lat, lng, outside):
    import src.agent.chat as chat_agent
    import src.api.main as main
    import src.storage.database as database

    monkeypatch.setattr(
        database, "DB_PATH", Path(footprint.conn.execute("PRAGMA database_list").fetchone()[2])
    )
    monkeypatch.setenv("FISHBOT_API_KEY", "test-key")
    monkeypatch.setattr(main, "_reserve_model_spend", lambda user: None)
    monkeypatch.setattr(
        chat_agent,
        "run_chat_api",
        lambda *a, **k: {
            "reply": "Available records.",
            "messages": [{"role": "assistant", "content": "Available records."}],
        },
    )
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {create_session(footprint, 1)}"}
    box = f"{lng - 0.01},{lat - 0.01},{lng + 0.01},{lat + 0.01}"
    response = client.get(f"/map/sections?bbox={box}", headers=headers)
    assert response.status_code == 200
    assert response.json()["coverage_notice"] == (NOTICE if outside else None)
    response = client.post(
        "/chat",
        headers=headers,
        json={
            "message": f"[The angler is looking at: Water (around {lat}, {lng}).]\nWhat is here?",
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert (NOTICE in result["reply"]) is outside
    assert result["messages"][-1]["content"] == result["reply"]
    assert "Available records." in result["reply"]


def test_general_coach_question_has_no_location_notice(footprint):
    assert coach_notice(footprint, "What is a darter?") is None
