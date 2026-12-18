"""Trip reflection: what reaches the model, and what happens when it fails.

Like the coaching tests, these assert the prompt the service builds rather than
the words that come back, because the prompt is the thing this code controls.
"""

import json
import logging
import types

import pytest

from src.models.context import ContextField, EmptyReason
from src.models.trip import OutingFacts, OutingStop
from src.services import trip_reflection
from src.services.context.render import render_outing, render_prior_visits

HOME = (43.5000, -79.7000)


@pytest.fixture
def db_conn(fast_db):
    return fast_db


@pytest.fixture(autouse=True)
def _no_web(monkeypatch):
    from src.models.context import EmptyReason

    monkeypatch.setattr(
        "src.services.context.escalation.escalate_records",
        lambda **kwargs: ([], EmptyReason.WEB_SEARCH_EMPTY),
    )


def _trip(db, *, user_id=1, date="2026-06-10", species=(), point=HOME, conditions=True):
    db["sessions"].insert({"date": date, "overall_notes": None, "user_id": user_id})
    session_id = db.execute("SELECT MAX(id) FROM sessions").fetchone()[0]
    db["stops"].insert(
        {
            "session_id": session_id,
            "user_id": user_id,
            "location_text": "Bronte Creek",
            "location_name": "Bronte Creek",
            "lat": point[0] if point else None,
            "lng": point[1] if point else None,
            "species_caught": json.dumps(list(species)),
            "was_productive": 1 if species else 0,
        }
    )
    if conditions:
        db["session_conditions"].insert(
            {
                "session_id": session_id,
                "user_id": user_id,
                "enrichment_source": "open_meteo",
                "air_temp_c": 18.5,
                "pressure_hpa": 1009.0,
                "season": "summer",
            }
        )
    return session_id


@pytest.fixture
def model(monkeypatch):
    """Install a model that records the request and answers with fixed text."""
    box: dict = {"text": "A likely reason is the front. [your log]"}

    class _Messages:
        def create(self, **kwargs):
            box["request"] = kwargs
            if box.get("fail"):
                raise RuntimeError("upstream exploded")
            return types.SimpleNamespace(
                model=kwargs["model"],
                usage=None,
                content=[types.SimpleNamespace(text=box["text"])],
            )

    monkeypatch.setattr(
        "src.llm.client.get_client", lambda: types.SimpleNamespace(messages=_Messages())
    )
    return box


def _facts(request) -> str:
    return request["messages"][0]["content"]


def _system(request) -> str:
    system = request["system"]
    return system if isinstance(system, str) else " ".join(b["text"] for b in system)


# -- the prompt ----------------------------------------------------------------


def test_a_blank_at_a_new_water_reads_as_a_first_look(db_conn):
    sid = _trip(db_conn)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "no fish logged (a blank)" in facts
    assert "this was a first look at this water" in facts
    assert "earlier visit(s)" not in facts


def test_a_blank_at_a_known_water_compares_with_earlier_visits(db_conn):
    _trip(db_conn, date="2026-05-01", species=["creek chub"])
    _trip(db_conn, date="2026-05-20")
    sid = _trip(db_conn, date="2026-06-10")
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "no fish logged (a blank)" in facts
    assert "2 earlier visit(s): 1 with fish, 1 blank" in facts
    assert "most recent earlier visit: 2026-05-20" in facts
    assert "caught here before: creek chub" in facts
    assert "first look" not in facts


def test_the_outing_is_not_counted_against_itself(db_conn):
    """A catch on this trip must not appear as evidence the water holds that fish."""
    sid = _trip(db_conn, species=["rock bass"])
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "caught rock bass" in facts
    assert "this was a first look at this water" in facts
    assert "caught here before" not in facts
    assert "rock bass:" not in facts  # no "your logged catch" record line for it


def test_every_fact_line_carries_its_label(db_conn):
    sid = _trip(db_conn, species=["rock bass"])
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    outing = facts.split("### Conditions when logged")[0]
    conditions = facts.split("### Conditions when logged")[1].split("\n\n")[0]
    for line in outing.splitlines() + conditions.splitlines():
        if line.startswith("- "):
            assert "[" in line or "(none" in line, line
    assert "air temp: 18.5 C [snapshot stored when this trip was logged (open_meteo)]" in facts
    assert "season: summer [calendar, from the trip date]" in facts


def test_a_missing_condition_is_a_gap_with_a_reason_not_a_blank_line(db_conn):
    sid = _trip(db_conn)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "- flow: (none — this data source does not cover this area)" in facts
    assert "- water temp: (none — no live source exists" in facts


def test_a_trip_with_no_snapshot_says_so(db_conn):
    sid = _trip(db_conn, conditions=False)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "conditions snapshot: (none" in facts
    assert "season: summer" in facts  # still known from the date


def test_a_stop_without_coordinates_says_what_that_costs(db_conn):
    sid = _trip(db_conn, point=None)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "has no coordinates" in facts


def test_other_users_trips_never_reach_the_prompt(db_conn):
    _trip(db_conn, user_id=2, date="2026-05-01", species=["largemouth bass"])
    sid = _trip(db_conn, user_id=1)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "largemouth bass" not in facts
    assert "this was a first look at this water" in facts


def test_someone_elses_trip_has_no_prompt(db_conn):
    sid = _trip(db_conn, user_id=2)
    assert trip_reflection.build_reflection_prompt(db_conn, sid, 1) is None


def test_the_style_block_is_rendered_even_when_the_style_is_unknown(db_conn):
    sid = _trip(db_conn)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "angler" in facts.lower()


def test_the_system_prompt_sent_carries_the_rules(db_conn, model):
    sid = _trip(db_conn)
    trip_reflection.reflect_on_session(db_conn, sid, user_id=1)
    system = _system(model["request"])
    assert "likely reasons" in system
    assert "Never claim certainty" in system


def test_history_is_rendered_once_and_labelled(db_conn):
    sid = _trip(db_conn)
    facts = trip_reflection.build_reflection_prompt(db_conn, sid, 1)
    assert "Your history here" not in facts
    assert "this was a first look at this water" in facts


@pytest.mark.parametrize(
    ("date", "season"),
    [("2026-01-15", "winter"), ("2026-04-02", "spring"), ("2026-07-30", "summer"),
     ("2026-11-30", "fall"), (None, None), ("not a date", None)],
)  # fmt: skip
def test_season_for(date, season):
    assert trip_reflection.season_for(date) == season


# -- the model call -------------------------------------------------------------


def test_reflection_is_stored_and_returned(db_conn, model):
    sid = _trip(db_conn)
    text = trip_reflection.reflect_on_session(db_conn, sid, user_id=1)
    assert text == model["text"]
    stored = db_conn.execute("SELECT reflection FROM sessions WHERE id = ?", [sid]).fetchone()[0]
    assert stored == model["text"]
    assert "likely reasons" in _system(model["request"])
    assert "first look" in _facts(model["request"])


def test_the_call_is_made_under_the_coaching_role(db_conn, model):
    from src import llm

    sid = _trip(db_conn)
    trip_reflection.reflect_on_session(db_conn, sid, user_id=1)
    assert model["request"]["model"] == llm.model_for("coaching")


def test_a_failing_model_leaves_the_trip_saved_with_no_reflection_and_a_warning(
    db_conn, model, caplog
):
    model["fail"] = True
    sid = _trip(db_conn)
    with caplog.at_level(logging.WARNING, logger="src.services.trip_reflection"):
        assert trip_reflection.reflect_on_session(db_conn, sid, user_id=1) is None
    assert any(
        r.levelno == logging.WARNING and "could not write the reflection" in r.message
        for r in caplog.records
    )
    assert db_conn.execute("SELECT COUNT(*) FROM sessions WHERE id = ?", [sid]).fetchone()[0] == 1
    assert (
        db_conn.execute("SELECT reflection FROM sessions WHERE id = ?", [sid]).fetchone()[0] is None
    )


def test_an_empty_reply_is_a_warning_and_not_stored(db_conn, model, caplog):
    model["text"] = "   "
    sid = _trip(db_conn)
    with caplog.at_level(logging.WARNING, logger="src.services.trip_reflection"):
        assert trip_reflection.reflect_on_session(db_conn, sid, user_id=1) is None
    assert any("empty reflection" in r.message for r in caplog.records)
    assert (
        db_conn.execute("SELECT reflection FROM sessions WHERE id = ?", [sid]).fetchone()[0] is None
    )


def test_a_trip_that_is_not_the_users_is_never_sent_to_the_model(db_conn, model):
    sid = _trip(db_conn, user_id=2)
    assert trip_reflection.reflect_on_session(db_conn, sid, user_id=1) is None
    assert "request" not in model


# -- render and models ------------------------------------------------------------


def test_outing_facts_blank_is_every_stop_blank():
    blank = OutingFacts(session_id=1, stops=[OutingStop(name="A"), OutingStop(name="B")])
    assert blank.is_blank
    mixed = OutingFacts(
        session_id=1, stops=[OutingStop(name="A"), OutingStop(name="B", species_caught=["x"])]
    )
    assert not mixed.is_blank
    assert not OutingFacts(session_id=1).is_blank  # no stops is unknown, not a blank


def test_render_outing_prints_gaps_with_their_reason():
    outing = OutingFacts(
        session_id=4,
        date="2026-06-10",
        stops=[OutingStop(name="Bronte Creek")],
        conditions={"flow": ContextField.empty(EmptyReason.SOURCE_DOES_NOT_COVER_AREA)},
    )
    text = render_outing(outing)
    assert "- stop 1, Bronte Creek: no fish logged (a blank) [your log]" in text
    assert "- flow: (none — this data source does not cover this area)" in text


def test_render_prior_visits_without_history_is_a_first_look():
    assert "first look" in render_prior_visits(None)


# -- the API ---------------------------------------------------------------------


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import src.services.trip_enrichment as enrichment
    import src.services.trip_enrichment_conditions as conditions
    import src.storage.database as database
    from src.api.main import app
    from src.auth.auth import create_session
    from src.storage.database import get_db

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "api_fishing.db")
    monkeypatch.setattr(enrichment, "enrich_session", lambda *a, **k: {})
    monkeypatch.setattr(conditions, "enrich_session_conditions", lambda *a, **k: None)
    headers = {"Authorization": f"Bearer {create_session(get_db(), 1)}"}
    return TestClient(app), headers


def _log(api, **body):
    from unittest.mock import patch

    client, headers = api
    parse = {
        "date": "2026-06-10",
        "stops": [{"location_text": "Bronte Creek", "lat": HOME[0], "lng": HOME[1]}],
    }
    with patch("src.services.trip_parser.parse_session_from_text", return_value=parse):
        return client.post("/log-trip", json={"text": "Bronte Creek.", **body}, headers=headers)


def test_log_trip_returns_the_reflection_and_sessions_serve_it(api, model):
    client, headers = api
    response = _log(api)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["reflection"] == model["text"]
    assert "first look" in _facts(model["request"])

    (listed,) = client.get("/sessions", headers=headers).json()["sessions"]
    assert listed["reflection"] == model["text"]
    one = client.get(f"/sessions/{data['session_id']}", headers=headers)
    assert one.status_code == 200
    assert one.json()["reflection"] == model["text"]


def test_a_failing_model_still_logs_the_trip_with_a_null_reflection(api, model, caplog):
    client, headers = api
    model["fail"] = True
    with caplog.at_level(logging.WARNING, logger="src.services.trip_reflection"):
        response = _log(api)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "logged"
    assert data["reflection"] is None
    assert any(r.levelno == logging.WARNING for r in caplog.records)

    (listed,) = client.get("/sessions", headers=headers).json()["sessions"]
    assert listed["id"] == data["session_id"]
    assert listed["reflection"] is None


def test_log_trip_makes_no_second_reservation_for_the_reflection(api, model, monkeypatch):
    import src.api.main as main

    spent = []
    real = main._reserve_model_spend
    monkeypatch.setattr(
        main, "_reserve_model_spend", lambda user, cost=1: (spent.append(cost), real(user, cost))
    )
    assert _log(api).status_code == 200
    assert spent == [1]


def test_a_trip_that_is_not_the_callers_is_a_404(api, model):
    from src.auth.auth import create_session
    from src.storage.database import get_db

    client, _ = api
    data = _log(api).json()
    get_db()["users"].insert({"id": 2, "username": "other", "role": "beta"})
    other = {"Authorization": f"Bearer {create_session(get_db(), 2)}"}
    assert client.get(f"/sessions/{data['session_id']}", headers=other).status_code == 404


def test_patching_a_trip_returns_its_reflection_too(api, model):
    client, headers = api
    data = _log(api).json()
    patched = client.patch(f"/sessions/{data['session_id']}", json={"rating": 3}, headers=headers)
    assert patched.status_code == 200
    assert patched.json()["reflection"] == model["text"]


def test_the_reflection_column_is_added_by_a_migration(tmp_path):
    from sqlite_utils import Database

    from src.storage.database import migrate_sessions_reflection

    db = Database(tmp_path / "old.db")
    db["sessions"].insert({"id": 1, "date": "2026-01-01"}, pk="id")
    migrate_sessions_reflection(db)
    migrate_sessions_reflection(db)  # idempotent
    assert db.execute("SELECT reflection FROM sessions").fetchone()[0] is None
