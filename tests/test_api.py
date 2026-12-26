"""FastAPI endpoint tests.

Tests that call /chat and /log-trip require a funded Anthropic API key
(those endpoints run the full agentic loop). They are marked accordingly
and will be skipped when credentials are unavailable.
"""

import os

import pytest
from fastapi.testclient import TestClient

from src.api.main import app

client = TestClient(app)

REQUIRES_API = pytest.mark.skipif(
    not os.environ.get("ANTHROPIC_API_KEY"),
    reason="ANTHROPIC_API_KEY not set",
)


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """Redirect every endpoint's get_db() call to a throwaway file.

    Endpoints call get_db() with no path argument, which resolves to the
    real data/fishing.db (or DATA_DIR/fishing.db) unless DB_PATH is patched.
    Without this, any write-endpoint test — including the @REQUIRES_API ones,
    which only skip locally because no ANTHROPIC_API_KEY is set — silently
    inserts rows into the real production database. Per CLAUDE.md, tests
    must never touch real user data.
    """
    import src.storage.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_fishing.db")


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_no_auth_required():
    response = client.get("/health")
    assert response.status_code == 200


def test_health_live_and_request_id():
    response = client.get("/health/live", headers={"X-Request-ID": "health-check-17"})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["X-Request-ID"] == "health-check-17"


def test_readiness_fails_when_map_database_is_empty():
    response = client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["db_opens"] is True
    assert body["checks"]["map_row_floors"] is False
    assert body["row_floors"]["map_segments"] > 0


@pytest.mark.parametrize("map_count, expected_count", [(0, 0), (2, 0), (2, 1), (2, 2), (2, 3)])
def test_readiness_requires_matching_nonempty_map(map_count, expected_count, monkeypatch):
    from src.api import main
    from src.storage.database import get_db

    monkeypatch.setattr(main, "_map_artifact_info", lambda: ("artifact-digest", expected_count))
    _populate_ready_tables()

    db = get_db()
    db.conn.executemany(
        "INSERT INTO map_segments (ogf_id, lat, lng) VALUES (?, 45, -79)",
        [(index,) for index in range(map_count)],
    )
    db.conn.commit()
    db.conn.close()

    response = client.get("/health/ready")
    body = response.json()
    consistent = map_count > 0 and map_count == expected_count
    assert response.status_code == (200 if consistent else 503)
    assert body["checks"]["map_artifact_consistent"] is consistent
    assert body["map_artifact_digest"] == "artifact-digest"
    assert body["map_rows"]["map_segments"] == map_count


def _populate_ready_tables(jurisdiction="CA-ON"):
    from src.storage.database import get_db
    from tests.test_storage_ownership import _insert_required

    db = get_db()
    for table, key in (("spots", "spot_id"), ("water_bodies", "water_body_id")):
        _insert_required(db, table, **{key: "ready", "jurisdiction": jurisdiction})
    db["species_ranges"].insert({"species": "test", "jurisdictions_present": f'["{jurisdiction}"]'})
    db["stream_segments"].insert({"ogf_id": 1, "jurisdiction": jurisdiction})
    db.conn.commit()
    db.conn.close()


@pytest.mark.parametrize("missing", ["spots", "water_bodies", "species_ranges", "stream_segments"])
def test_readiness_names_missing_jurisdiction_table(missing, monkeypatch):
    from src.api import main
    from src.storage.database import get_db

    _populate_ready_tables()
    db = get_db()
    db.execute(f'DELETE FROM "{missing}"')
    db["map_segments"].insert({"ogf_id": 1, "lat": 43, "lng": -79})
    db.conn.commit()
    db.conn.close()
    monkeypatch.setattr(main, "_map_artifact_info", lambda: ("digest", 1))
    body = client.get("/health/ready")
    assert body.status_code == 503
    assert body.json()["checks"][f"{missing}_row_floor"] is False
    assert body.json()["map_rows"][missing] == 0


def test_readiness_does_not_count_other_jurisdictions(monkeypatch):
    from src.api import main

    _populate_ready_tables("US-MI")
    monkeypatch.setattr(main, "_map_artifact_info", lambda: ("digest", 1))
    body = client.get("/health/ready").json()
    for table in ("spots", "water_bodies", "species_ranges", "stream_segments"):
        assert body["checks"][f"{table}_row_floor"] is False


@REQUIRES_API
def test_chat_basic():
    response = client.post(
        "/chat",
        json={
            "message": "What fish can I catch near Oakville Ontario?",
            "conversation_history": [],
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert "reply" in data
    assert len(data["reply"]) > 0
    assert "conversation_history" in data


@REQUIRES_API
def test_chat_maintains_history():
    r1 = client.post(
        "/chat",
        json={
            "message": "I'm planning to fish the Credit River",
            "conversation_history": [],
        },
    )
    assert r1.status_code == 200
    history = r1.json()["conversation_history"]
    assert len(history) >= 2

    r2 = client.post(
        "/chat",
        json={
            "message": "What species should I target there?",
            "conversation_history": history,
        },
    )
    assert r2.status_code == 200


@REQUIRES_API
def test_log_trip_endpoint():
    response = client.post(
        "/log-trip",
        json={"text": "Fished Bronte Creek today, caught a creek chub on worm."},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "logged"
    assert "session_id" in data


def test_api_key_unset_refuses(monkeypatch):
    """With FISHBOT_API_KEY unset, protected endpoints refuse (503), even with a header."""
    monkeypatch.delenv("FISHBOT_API_KEY", raising=False)
    response = client.post(
        "/ingest/data",
        json={"lat": 43.45, "lng": -79.72, "radius_km": 1},
        headers={"X-Api-Key": "anything"},
    )
    assert response.status_code == 503


def test_api_key_empty_refuses(monkeypatch):
    monkeypatch.setenv("FISHBOT_API_KEY", "")
    response = client.post("/ingest/data", json={"lat": 43.45, "lng": -79.72, "radius_km": 1})
    assert response.status_code == 503


def test_api_key_wrong_refuses(monkeypatch):
    monkeypatch.setenv("FISHBOT_API_KEY", "right-key")
    response = client.post(
        "/ingest/data",
        json={"lat": 43.45, "lng": -79.72, "radius_km": 1},
        headers={"X-Api-Key": "wrong-key"},
    )
    assert response.status_code == 401
    response = client.post("/ingest/data", json={"lat": 43.45, "lng": -79.72, "radius_km": 1})
    assert response.status_code == 401


@pytest.mark.parametrize("body", [{}, {"query": "trout", "lat": 43.45, "lng": -79.72}])
def test_server_ingest_routes_refuse_with_cli_directions(monkeypatch, body):
    monkeypatch.setenv("FISHBOT_API_KEY", "test-key")
    headers = {"X-Api-Key": "test-key"}

    for path in (
        "/ingest",
        "/ingest/data",
    ):
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 410, (path, response.status_code, response.text)
        assert "fishbot weekly-ingest" in response.json()["detail"]
        assert "fishbot ingest-source" in response.json()["detail"]


@pytest.mark.parametrize("province", ["bc", "ab", "qc", "mb", "sk", "national", "tidal"])
def test_per_province_ingest_routes_are_retired(monkeypatch, province):
    """One generic `fishbot ingest-source` replaced /ingest/data-<prov>; the routes are gone."""
    monkeypatch.setenv("FISHBOT_API_KEY", "test-key")
    response = client.post(f"/ingest/data-{province}", json={}, headers={"X-Api-Key": "test-key"})
    assert response.status_code in (404, 405), response.status_code


def test_admin_token_refuses_without_key(monkeypatch):
    monkeypatch.delenv("FISHBOT_API_KEY", raising=False)
    assert client.post("/admin/token").status_code == 503
    monkeypatch.setenv("FISHBOT_API_KEY", "right-key")
    assert client.post("/admin/token").status_code == 401
    assert client.post("/admin/token", headers={"X-Api-Key": "bad"}).status_code == 401


def _apikey_headers(monkeypatch):
    monkeypatch.setenv("FISHBOT_API_KEY", "test-key")
    return {"X-Api-Key": "test-key"}


def test_log_trip_photo_rejects_unsupported_content_type(monkeypatch):
    headers = _apikey_headers(monkeypatch)
    response = client.post(
        "/log-trip/photo",
        data={"text": "Fished Bronte Creek, caught a creek chub"},
        files={"photo": ("catch.pdf", b"not an image", "application/pdf")},
        headers=headers,
    )
    assert response.status_code == 400


def test_log_trip_photo_requires_text_field(monkeypatch):
    import io

    from PIL import Image

    headers = _apikey_headers(monkeypatch)
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, format="JPEG")
    response = client.post(
        "/log-trip/photo",
        files={"photo": ("catch.jpg", buf.getvalue(), "image/jpeg")},
        headers=headers,
    )
    assert response.status_code == 400


def test_log_trip_photo_saves_file_and_logs_session(monkeypatch, tmp_path):
    import io
    from unittest.mock import patch

    from PIL import Image

    from src.services import photo_storage

    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    headers = _apikey_headers(monkeypatch)

    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color=(60, 110, 70)).save(buf, format="JPEG")

    canned_parse = {
        "date": "2026-06-01",
        "stops": [
            {
                "location_text": "Bronte Creek",
                "species_caught": ["creek chub"],
            }
        ],
    }
    with patch("src.services.trip_parser.parse_session_from_text", return_value=canned_parse):
        response = client.post(
            "/log-trip/photo",
            data={"text": "Fished Bronte Creek, caught a creek chub"},
            files={"photo": ("catch.jpg", buf.getvalue(), "image/jpeg")},
            headers=headers,
        )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "logged"
    assert data["photo_url"].startswith("/photos/")
    assert (tmp_path / "photos").exists()


def test_photo_access_is_owner_only(monkeypatch, tmp_path):
    import io
    from pathlib import Path

    from fastapi import UploadFile
    from PIL import Image

    from src.auth.auth import create_session
    from src.services import photo_storage
    from src.storage.database import get_db

    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, format="JPEG")
    photo = photo_storage.save_photo(
        UploadFile(file=io.BytesIO(buf.getvalue()), headers={"content-type": "image/jpeg"})
    )
    db = get_db()
    owner = db["users"].insert({"username": "photo-owner"}).last_pk
    other = db["users"].insert({"username": "photo-other"}).last_pk
    owner_headers = {"Authorization": f"Bearer {create_session(db, owner)}"}
    other_headers = {"Authorization": f"Bearer {create_session(db, other)}"}
    session = db["sessions"].insert({"user_id": owner, "date": "2026-11-19"}).last_pk
    stop = db["stops"].insert({"session_id": session, "location_text": "Creek"}).last_pk
    catch = (
        db["catches"]
        .insert(
            {
                "stop_id": stop,
                "session_id": session,
                "user_id": owner,
                "species": "creek chub",
                "photo_path": photo["path"],
                "photo_url": photo["url"],
            }
        )
        .last_pk
    )
    db.conn.commit()

    assert client.get(photo["url"]).status_code == 401
    assert client.get(photo["url"], headers=other_headers).status_code == 404
    # The JSON-only logging route accepts photo URLs, but never a disk path.
    db["catches"].insert(
        {
            "stop_id": stop,
            "session_id": session,
            "user_id": other,
            "species": "creek chub",
            "photo_url": photo["url"],
        }
    )
    db.conn.commit()
    assert client.get(photo["url"], headers=other_headers).status_code == 404
    response = client.get(photo["url"], headers=owner_headers)
    assert response.status_code == 200
    assert response.content == Path(photo["path"]).read_bytes()
    assert response.headers["cache-control"] == "private, no-store"
    assert client.get("/photos/missing.jpg", headers=owner_headers).status_code == 404

    db["catches"].delete(catch)
    db.conn.commit()
    assert client.get(photo["url"], headers=owner_headers).status_code == 404
    db.conn.close()


def test_log_trip_photo_rejects_100_megapixel_png(monkeypatch, tmp_path):
    import io

    from PIL import Image

    from src.services import photo_storage

    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    buf = io.BytesIO()
    Image.new("1", (10000, 10000)).save(buf, format="PNG")
    response = client.post(
        "/log-trip/photo",
        data={"text": "Caught a fish"},
        files={"photo": ("large.png", buf.getvalue(), "image/png")},
        headers=_apikey_headers(monkeypatch),
    )
    assert response.status_code == 400
    assert "40 million pixels" in response.json()["detail"]
    assert not (tmp_path / "photos").exists()


@REQUIRES_API
def test_log_trip_with_photo_metadata():
    """Photo GPS and timestamp should be accepted and reflected in response."""
    response = client.post(
        "/log-trip",
        json={
            "text": "Fished Bronte Creek, caught a creek chub",
            "photo_lat": 43.45,
            "photo_lng": -79.72,
            "photo_taken_at": "2025-06-14T08:30:00",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "logged"
    assert data["stops_logged"] >= 1


def test_log_trip_json_with_catches_json_persists_structured_fields(monkeypatch):
    """The multi-catch UI's catches_json field must actually persist
    count/size/bait, not just get silently accepted and ignored."""
    import json
    from unittest.mock import patch

    from src.storage.catches import get_catches_for_session
    from src.storage.database import get_db

    canned_parse = {
        "date": "2026-06-01",
        "stops": [
            {
                "location_text": "Bronte Creek",
                "species_caught": ["smallmouth bass", "rock bass"],
            }
        ],
    }
    catches_json = json.dumps(
        [
            {
                "species": "smallmouth bass",
                "count": 2,
                "biggest_size_cm": 35.0,
                "bait": "spinnerbait",
            },
        ]
    )
    headers = _apikey_headers(monkeypatch)
    with patch("src.services.trip_parser.parse_session_from_text", return_value=canned_parse):
        response = client.post(
            "/log-trip",
            json={
                "text": "Caught 2 smallmouth bass on spinnerbait and a rock bass.",
                "catches_json": catches_json,
            },
            headers=headers,
        )
    assert response.status_code == 200
    session_id = response.json()["session_id"]

    db = get_db()
    catches = {c["species"]: c for c in get_catches_for_session(db, session_id)}
    assert catches["smallmouth bass"]["count"] == 2
    assert catches["smallmouth bass"]["biggest_size_cm"] == 35.0
    assert catches["smallmouth bass"]["bait"] == "spinnerbait"
    # rock bass wasn't in catches_json — untouched, old NL-only behavior.
    assert catches["rock bass"]["count"] is None


def test_log_trip_json_with_fast_tally_catch_persists_as_unidentified(monkeypatch):
    """A bare '+1 fish' tap sent through catches_json (no species, no photo,
    source='fast_tally') must persist as its own confirmed-but-unidentified
    catch row, with caught_at preserved — the one true end-to-end path
    through _normalize_structured_catches -> log_session -> DB."""
    import json
    from unittest.mock import patch

    from src.storage.catches import get_catches_for_session
    from src.storage.database import get_db

    canned_parse = {
        "date": "2026-07-19",
        "stops": [{"location_text": "Sixteen Mile Creek", "species_caught": []}],
    }
    catches_json = json.dumps(
        [
            {"source": "fast_tally", "count": 1, "caught_at": "2026-07-19T14:03:00"},
        ]
    )
    headers = _apikey_headers(monkeypatch)
    with patch("src.services.trip_parser.parse_session_from_text", return_value=canned_parse):
        response = client.post(
            "/log-trip",
            json={"text": "Fishing trip.", "catches_json": catches_json},
            headers=headers,
        )
    assert response.status_code == 200
    session_id = response.json()["session_id"]

    db = get_db()
    catches = get_catches_for_session(db, session_id)
    assert len(catches) == 1
    assert catches[0]["species"] == "unidentified sp."
    assert catches[0]["species_confirmed"] == 1
    assert catches[0]["caught_at"] == "2026-07-19T14:03:00"
    assert response.json()["pending_catches"] == []


def test_log_trip_response_includes_summary_card_fields(monkeypatch):
    """The end-of-session summary card reads location_name/conditions/catches
    off the /log-trip(/photo) response — must actually be present, not just
    silently absent because nothing wires them through."""
    import json
    from unittest.mock import patch

    canned_parse = {
        "date": "2026-07-20",
        "stops": [
            {
                "location_text": "Sixteen Mile Creek",
                "location_name": "Sixteen Mile Creek",
                "species_caught": [],
            }
        ],
    }
    catches_json = json.dumps(
        [
            {
                "species": "smallmouth bass",
                "count": 1,
                "biggest_size_cm": 35.0,
                "bait": "spinnerbait",
            },
            {"source": "fast_tally", "count": 1, "caught_at": "2026-07-20T14:00:00"},
        ]
    )
    headers = _apikey_headers(monkeypatch)
    with patch("src.services.trip_parser.parse_session_from_text", return_value=canned_parse):
        response = client.post(
            "/log-trip",
            json={"text": "Sixteen Mile Creek.", "catches_json": catches_json},
            headers=headers,
        )
    assert response.status_code == 200
    data = response.json()
    assert data["location_name"] == "Sixteen Mile Creek"
    # No lat/lng in the canned parse, so condition enrichment never ran —
    # must be an honest None, not a missing key.
    assert data["conditions"] is None

    assert len(data["catches"]) == 2
    by_species = {c["species"]: c for c in data["catches"]}
    assert by_species["smallmouth bass"]["is_new_pb"] is True
    assert by_species["smallmouth bass"]["biggest_size_cm"] == 35.0
    assert by_species["unidentified sp."]["is_new_pb"] is False
    assert by_species["unidentified sp."]["biggest_size_cm"] is None


def test_confirm_species_endpoint_returns_is_new_pb(monkeypatch, tmp_path):
    """The summary card's PB flag depends on this — a "let vision suggest
    it" detailed catch (no typed species) doesn't know its real species
    until this call, so is_new_pb can only be reported here, not at
    insert time. Mirrors the live E2E finding: vision guessed "warmouth"
    at insert (which trivially became that placeholder's first-ever PB),
    then the user corrected it to "smallmouth bass" — a species with no
    prior record — via this endpoint."""
    import io
    from unittest.mock import patch

    from PIL import Image

    from src.auth.auth import create_session
    from src.services import photo_storage
    from src.storage.database import get_db

    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    headers = _apikey_headers(monkeypatch)

    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color=(60, 110, 70)).save(buf, format="JPEG")

    canned_parse = {
        "date": "2026-07-20",
        "stops": [{"location_text": "Sixteen Mile Creek", "species_caught": []}],
    }
    with (
        patch("src.services.trip_parser.parse_session_from_text", return_value=canned_parse),
        patch(
            "src.services.trip_logger._photo_species_candidates",
            return_value={
                "screened": True,
                "unresolved": False,
                "note": None,
                "candidates": [{"species": "warmouth", "confidence": "medium"}],
            },
        ),
    ):
        response = client.post(
            "/log-trip/photo",
            data={"text": "Sixteen Mile Creek.", "catches_json": '[{"biggest_size_cm": 40.0}]'},
            files={"photo": ("catch.jpg", buf.getvalue(), "image/jpeg")},
            headers=headers,
        )
    assert response.status_code == 200
    data = response.json()
    catch_id = data["pending_catches"][0]["catch_id"]
    # Insert-time provisional species is the vision guess, not the real ID.
    assert data["catches"][0]["species"] == "warmouth"

    # confirm-species requires a real Bearer token (no X-Api-Key fallback,
    # unlike /log-trip) — mint one for user_id=1, the same admin/apikey
    # fallback user the catch above was inserted under.
    token = create_session(get_db(), user_id=1)
    confirm_response = client.post(
        f"/catches/{catch_id}/confirm-species",
        json={"species": "smallmouth bass"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert confirm_response.status_code == 200
    assert confirm_response.json()["is_new_pb"] is True


def test_log_trip_malformed_catches_json_degrades_gracefully(monkeypatch):
    """Garbage catches_json must not 500 the request — falls back to
    text-only logging, same as if the field were absent."""
    from unittest.mock import patch

    canned_parse = {
        "date": "2026-06-01",
        "stops": [{"location_text": "Bronte Creek", "species_caught": ["creek chub"]}],
    }
    headers = _apikey_headers(monkeypatch)
    with patch("src.services.trip_parser.parse_session_from_text", return_value=canned_parse):
        response = client.post(
            "/log-trip",
            json={"text": "Fished Bronte Creek, caught a creek chub", "catches_json": "not json"},
            headers=headers,
        )
    assert response.status_code == 200
    assert response.json()["status"] == "logged"


@pytest.mark.parametrize("with_photo", [False, True])
@pytest.mark.parametrize("empty_parse", [False, True])
def test_log_trip_selected_location_is_authoritative(
    monkeypatch, tmp_path, with_photo, empty_parse
):
    from unittest.mock import patch

    from src.services import photo_storage
    from src.storage.database import get_db

    monkeypatch.setattr("src.services.trip_enrichment.enrich_session", lambda *a, **k: {})
    monkeypatch.setattr("src.services.trip_logger._enrich_conditions", lambda *a, **k: None)
    monkeypatch.setattr("src.services.trip_logger._photo_species_candidates", lambda *a, **k: None)
    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    parsed = {
        "date": "2026-06-01",
        "stops": []
        if empty_parse
        else [
            {
                "location_text": "Bronte Creek below the bridge",
                "location_name": "Bronte Creek",
                "lat": 43.4,
                "lng": -79.6,
                "ohn_segment_id": 99,
                "species_caught": ["creek chub", "rainbow darter"],
                "was_productive": True,
            }
        ],
    }
    fields = {
        "text": "Went fishing. Fished Bronte Creek below the bridge.",
        "selected_lat": 43.45,
        "selected_lng": -79.72,
        "selected_name": "Selected point",
        "catches_json": "[]"
        if empty_parse
        else ('[{"species":"creek chub","count":2},{"species":"rainbow darter","count":1}]'),
    }
    headers = _apikey_headers(monkeypatch)
    with patch("src.services.trip_parser.parse_session_from_text", return_value=parsed):
        if with_photo:
            import io

            from PIL import Image

            image = io.BytesIO()
            Image.new("RGB", (2, 2)).save(image, format="PNG")
            response = client.post(
                "/log-trip/photo",
                data=fields,
                headers=headers,
                files={"photo": ("water.png", image.getvalue(), "image/png")},
            )
        else:
            response = client.post("/log-trip", json=fields, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["stops_logged"] == 1
    db = get_db()
    stop = next(db["stops"].rows_where("session_id = ?", [result["session_id"]]))
    assert (stop["lat"], stop["lng"]) == (43.45, -79.72)
    assert stop["location_name"] == "Selected point"
    assert stop["location_method"] == "user_selected"
    assert stop["ohn_segment_id"] is None
    catches = list(db["catches"].rows_where("session_id = ?", [result["session_id"]]))
    assert len(catches) == (0 if empty_parse else 2)
    if empty_parse:
        assert stop["was_productive"] == 0
    if with_photo:
        assert stop["photo_url"]
    db.conn.close()


@pytest.mark.parametrize("with_photo", [False, True])
@pytest.mark.parametrize("blank", [False, True])
def test_structured_trip_persists_without_text_parser(monkeypatch, tmp_path, with_photo, blank):
    import io
    import json
    import types
    from unittest.mock import Mock

    from PIL import Image

    from src.services import photo_storage
    from src.storage.database import get_db

    parser = Mock(side_effect=AssertionError("Structured input must not be parsed"))

    def _complete(role, **kwargs):
        # Reflection is the one model call a logged trip makes. Any other call
        # would mean the text parser ran on structured input.
        assert kwargs.get("caller") == "trip_reflection", "No trip_parse model call expected"
        return types.SimpleNamespace(
            content=[types.SimpleNamespace(text="A likely reason. [your log]")]
        )

    complete = Mock(side_effect=_complete)
    monkeypatch.setattr("src.services.trip_parser.parse_session_from_text", parser)
    monkeypatch.setattr("src.llm.complete", complete)
    monkeypatch.setattr("src.services.trip_enrichment.enrich_session", lambda *a, **k: {})
    monkeypatch.setattr("src.services.trip_logger._enrich_conditions", lambda *a, **k: None)
    monkeypatch.setattr("src.services.trip_logger._photo_species_candidates", lambda *a, **k: None)
    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    catches = (
        []
        if blank
        else [
            {"species": "Creek Chub", "count": 2, "biggest_size_cm": 14.5, "source": "detailed"},
            {"species": "Rainbow Darter", "count": 1, "source": "detailed"},
        ]
    )
    fields = {
        "catches_json": json.dumps(catches),
        "notes": "Fished Bronte Creek below the bridge.",
        "selected_lat": 43.45,
        "selected_lng": -79.72,
        "selected_name": "Selected point",
        "started_at": "2026-11-25T14:00:00+00:00",
        "ended_at": "2026-11-25T16:00:00+00:00",
    }
    from src.auth.auth import create_session

    db = get_db()
    user_id = db["users"].insert({"username": "structured-logger"}).last_pk
    headers = {"Authorization": f"Bearer {create_session(db, user_id)}"}
    db.conn.close()
    if with_photo:
        image = io.BytesIO()
        Image.new("RGB", (2, 2)).save(image, format="PNG")
        response = client.post(
            "/log-trip/photo",
            data=fields,
            headers=headers,
            files={"photo": ("catch.png", image.getvalue(), "image/png")},
        )
    else:
        response = client.post("/log-trip", json=fields, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["stops_logged"] == 1
    parser.assert_not_called()
    assert [c.kwargs.get("caller") for c in complete.call_args_list] == ["trip_reflection"]
    db = get_db()
    try:
        session = db["sessions"].get(result["session_id"])
        assert session["overall_notes"] == fields["notes"]
        assert session["started_at"] == fields["started_at"]
        assert session["ended_at"] == fields["ended_at"]
        stop = next(db["stops"].rows_where("session_id = ?", [result["session_id"]]))
        assert (stop["lat"], stop["lng"]) == (43.45, -79.72)
        assert bool(stop["was_productive"]) is not blank
        # Only confirmed species are projected; with a photo the catches are
        # pending vision suggestions until the user confirms them.
        expected_species = [] if with_photo else [catch["species"] for catch in catches]
        assert json.loads(stop["species_caught"]) == expected_species
        rows = list(db["catches"].rows_where("session_id = ?", [result["session_id"]]))
        assert len(rows) == len(catches)
        by_species = {row["species"]: row for row in rows}
        for catch in catches:
            row = by_species[catch["species"]]
            assert row["count"] == catch["count"]
            assert row["biggest_size_cm"] == catch.get("biggest_size_cm")
            assert bool(row["species_confirmed"]) is not with_photo
            if with_photo:
                assert row["photo_url"] == result["photo_url"]
                assert row["photo_path"]
        if with_photo:
            assert stop["photo_url"] == result["photo_url"]
    finally:
        db.conn.close()
    sessions = client.get("/sessions", headers=headers).json()["sessions"]
    logged = next(s for s in sessions if s["id"] == result["session_id"])
    assert logged["notes"] == fields["notes"]
    assert len(logged["catches"]) == len(catches)
    assert set(logged["species_caught"]) == set(expected_species)
    assert len(result["pending_catches"]) == (len(catches) if with_photo else 0)
    if with_photo and not blank:
        photo_response = client.get(result["photo_url"], headers=headers)
        assert photo_response.status_code == 200
        with Image.open(io.BytesIO(photo_response.content)) as saved_image:
            assert saved_image.size == (2, 2)
            saved_image.load()
        db = get_db()
        try:
            other_id = db["users"].insert({"username": "other-logger"}).last_pk
            other_headers = {"Authorization": f"Bearer {create_session(db, other_id)}"}
        finally:
            db.conn.close()
        assert client.get(result["photo_url"], headers=other_headers).status_code == 404


@pytest.mark.parametrize("catches_json", ["not json", "{}", "[null]"])
def test_structured_trip_rejects_invalid_catches_without_text(monkeypatch, catches_json):
    response = client.post(
        "/log-trip",
        json={"catches_json": catches_json},
        headers=_apikey_headers(monkeypatch),
    )
    assert response.status_code == 400
