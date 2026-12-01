"""Exposure writes and later-stop matching stay scoped to the viewing angler."""

import json

from src.storage.exposures import exposure_counts, exposure_visits, record_exposure


def test_exposure_matches_only_later_nearby_owned_stops(db):
    db.execute(
        "INSERT INTO pins(user_id, name, lat, lng, jurisdiction) "
        "VALUES (2, 'River', 43.5, -79.7, 'CA-ON')"
    )
    pin_id = db.execute("SELECT id FROM pins WHERE user_id = 2").fetchone()[0]
    db.execute("INSERT INTO sessions(id, user_id, date) VALUES (10, 2, '2026-01-01')")
    db.execute(
        "INSERT INTO stops(id, session_id, user_id, location_text, lat, lng, created_at) "
        "VALUES (20, 10, 2, 'River', 43.501, -79.7, '2026-01-02T12:00:00')"
    )
    db.execute("INSERT INTO sessions(id, user_id, date) VALUES (11, 3, '2026-01-01')")
    db.execute(
        "INSERT INTO stops(id, session_id, user_id, location_text, lat, lng, created_at) "
        "VALUES (21, 11, 3, 'Other angler', 43.5, -79.7, '2026-01-02T12:00:00')"
    )
    record_exposure(db, 2, "pins_today", [pin_id], [1])
    db.execute("UPDATE exposures SET shown_at = '2026-01-01T12:00:00' WHERE user_id = 2")

    rows = exposure_visits(db, 2)
    assert rows[0]["visited_item_ids"] == [pin_id]
    assert rows[0]["stop_ids"] == [20]
    assert exposure_counts(db, 2) == (1, 1)


def test_far_stop_does_not_count_as_a_visit(db):
    db.execute(
        "INSERT INTO pins(user_id, name, lat, lng, jurisdiction) "
        "VALUES (2, 'River', 43.5, -79.7, 'CA-ON')"
    )
    pin_id = db.execute("SELECT id FROM pins WHERE user_id = 2").fetchone()[0]
    db.execute("INSERT INTO sessions(id, user_id, date) VALUES (10, 2, '2026-01-01')")
    db.execute(
        "INSERT INTO stops(id, session_id, user_id, location_text, lat, lng, created_at) "
        "VALUES (20, 10, 2, 'Far', 43.51, -79.7, '2026-01-02T12:00:00')"
    )
    record_exposure(db, 2, "pins_today", [pin_id], [1])
    db.execute("UPDATE exposures SET shown_at = '2026-01-01T12:00:00' WHERE user_id = 2")
    assert exposure_counts(db, 2) == (1, 0)


def test_chat_explore_tool_result_records_the_named_candidate(db, monkeypatch):
    import src.agent.chat as chat
    import src.storage.database as database

    db.execute(
        "INSERT INTO stream_segments(ogf_id, centroid_lat, centroid_lng) VALUES (123, 43.5, -79.7)"
    )
    monkeypatch.setattr(database, "get_db", lambda: db)
    monkeypatch.setattr(
        chat,
        "execute_tool",
        lambda *_args, **_kwargs: "1. Bronte Creek (43.5000, -79.7000) — score 0.9",
    )
    chat._execute_tool("explore_water", {}, user_id=2, request_id="req-123")

    row = db.execute(
        "SELECT kind, item_ids, ranks, request_id FROM exposures WHERE user_id = 2"
    ).fetchone()
    assert row == ("chat_explore", "[123]", "[1]", "req-123")


def test_chat_describe_named_place_records_resolved_segments(db, monkeypatch):
    import src.agent.chat as chat
    from src.agent import tools
    from src.models.context import EmptyReason

    monkeypatch.setattr(tools, "get_db", lambda: db)
    monkeypatch.setattr(
        "src.services.context.escalation.escalate_records",
        lambda **kwargs: ([], EmptyReason.WEB_SEARCH_EMPTY),
    )
    db.execute(
        "INSERT INTO stream_segments(ogf_id, name, centroid_lat, centroid_lng) "
        "VALUES (123, 'Bronte Creek', 43.5, -79.7)"
    )
    result = chat._execute_tool(
        "describe_place", {"query": "Bronte Creek"}, user_id=2, request_id="req-place"
    )
    assert "Bronte Creek" in result
    row = db.execute(
        "SELECT kind, item_ids, ranks, request_id FROM exposures WHERE user_id = 2"
    ).fetchone()
    assert row == ("chat_describe_place", "[123]", "[1]", "req-place")

    db.execute("UPDATE exposures SET shown_at = '2026-01-01T12:00:00' WHERE user_id = 2")
    db.execute("INSERT INTO sessions(id, user_id, date) VALUES (10, 2, '2026-01-02')")
    db.execute(
        "INSERT INTO stops(id, session_id, user_id, location_text, lat, lng, created_at) "
        "VALUES (20, 10, 2, 'Bronte Creek', 43.501, -79.7, '2026-01-02T12:00:00')"
    )
    assert exposure_counts(db, 2) == (1, 1)

    unresolved = chat._execute_tool(
        "describe_place", {"query": "Nowhere Creek"}, user_id=2, request_id="req-missing"
    )
    assert json.loads(unresolved)["resolved"] is False
    assert db.execute("SELECT COUNT(*) FROM exposures WHERE user_id = 2").fetchone()[0] == 1
