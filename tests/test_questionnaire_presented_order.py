"""The left-to-right order of each this-or-that pair is kept with its answer.

The order is random per session, so a lean toward the left card would be invisible unless
the order is recorded alongside what was chosen. It never changes what an answer means.
"""

import shutil

import pytest
from fastapi.testclient import TestClient

import src.storage.database as database
from src.api.main import app
from src.auth.auth import generate_invite_code
from src.models.questionnaire import AnswerError
from src.services.questionnaire import apply_answers, load_canned_answers, load_question_set
from src.storage import questionnaire as store

QS = load_question_set()
PAIRS = ["depth_or_breadth", "familiar_or_new", "size_interest", "small_fish"]
SHOWN = {"depth_or_breadth": ["a", "b"], "familiar_or_new": ["b", "a"]}


@pytest.fixture
def canned():
    return load_canned_answers()


@pytest.fixture
def client(tmp_path, monkeypatch, migrated_template_db):
    shutil.copy(migrated_template_db, tmp_path / "api.db")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "api.db")
    monkeypatch.setattr(app, "dependency_overrides", {})
    return TestClient(app)


def _signup(client, name, answers, **extra):
    code = generate_invite_code(database.get_db())
    return client.post(
        "/auth/signup", json={"code": code, "username": name, "answers": answers, **extra}
    )


def _auth(r):
    return {"Authorization": f"Bearer {r.json()['token']}"}


# ── the rule ─────────────────────────────────────────────────────────────────


def test_an_order_is_two_options_in_either_sequence():
    assert QS.validate_presented_order(SHOWN) == SHOWN
    assert QS.validate_presented_order(None) == {}
    assert QS.validate_presented_order({}) == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"depth_or_breadth": ["a"]},
        {"depth_or_breadth": ["a", "a"]},
        {"depth_or_breadth": ["a", "b", "both"]},
        {"depth_or_breadth": "ab"},
        {"depth_or_breadth": ["left", "right"]},
        {"water_access": ["a", "b"]},  # not a this-or-that question
        {"nonsense": ["a", "b"]},
        ["a", "b"],
    ],
)
def test_a_malformed_order_is_refused_not_quietly_dropped(bad):
    with pytest.raises(AnswerError):
        QS.validate_presented_order(bad)


# ── signup ───────────────────────────────────────────────────────────────────


def test_signup_stores_the_order_each_pair_was_shown_in_with_its_answer(client, canned):
    r = _signup(client, "ann", canned["regular"], presented_order=SHOWN)
    assert r.status_code == 200, r.text
    db = database.get_db()
    assert store.get_presented_order(db, r.json()["user_id"]) == SHOWN
    # It sits on the answer's own row, so one query joins an answer to the order it was given in.
    row = db.execute(
        "SELECT value, presented_order FROM questionnaire_answers WHERE user_id = ? AND key = ?",
        [r.json()["user_id"], "familiar_or_new"],
    ).fetchone()
    assert row == ('"a"', '["b", "a"]')


def test_a_pair_the_client_did_not_report_has_no_order_not_a_guessed_one(client, canned):
    r = _signup(client, "bea", canned["regular"], presented_order=SHOWN)
    stored = store.get_presented_order(database.get_db(), r.json()["user_id"])
    assert set(stored) == set(SHOWN) and "size_interest" not in stored


def test_signup_without_an_order_still_works_and_records_none(client, canned):
    r = _signup(client, "cy", canned["regular"])
    assert r.status_code == 200
    assert store.get_presented_order(database.get_db(), r.json()["user_id"]) == {}


def test_a_malformed_order_stops_the_signup_and_spends_nothing(client, canned):
    db = database.get_db()
    users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    code = generate_invite_code(db)
    body = {
        "code": code,
        "username": "dee",
        "answers": canned["regular"],
        "presented_order": {"size_interest": ["a", "c"]},
    }
    r = client.post("/auth/signup", json=body)
    assert r.status_code == 422
    assert "presented_order.size_interest" in r.json()["detail"]["problems"]
    assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users
    body["presented_order"] = SHOWN
    assert client.post("/auth/signup", json=body).status_code == 200  # the invite was not spent


# ── settings edits ───────────────────────────────────────────────────────────


def test_an_edit_records_the_order_shown_for_the_new_answer(client, canned):
    r = _signup(client, "eli", canned["regular"], presented_order=SHOWN)
    h = _auth(r)
    answers = client.get("/profile/questionnaire", headers=h).json()["answers"]
    answers["familiar_or_new"] = "b"
    put = client.put(
        "/profile/questionnaire",
        json={"answers": answers, "presented_order": {"familiar_or_new": ["a", "b"]}},
        headers=h,
    )
    assert put.status_code == 200, put.text
    db = database.get_db()
    now = store.get_presented_order(db, r.json()["user_id"])
    assert now["familiar_or_new"] == ["a", "b"]  # what this save showed
    assert now["depth_or_breadth"] == ["a", "b"]  # unchanged, not shown again: carried over
    assert store.get_presented_order(db, r.json()["user_id"], "goals-style-1") == SHOWN


def test_an_answer_that_changed_without_its_order_being_shown_has_none(client, canned):
    r = _signup(client, "fay", canned["regular"], presented_order=SHOWN)
    h = _auth(r)
    answers = client.get("/profile/questionnaire", headers=h).json()["answers"]
    answers["depth_or_breadth"] = "b"  # a different answer; its order was not reported
    client.put("/profile/questionnaire", json={"answers": answers}, headers=h)
    now = store.get_presented_order(database.get_db(), r.json()["user_id"])
    assert "depth_or_breadth" not in now  # the old order belonged to the old answer
    assert now["familiar_or_new"] == ["b", "a"]  # the unchanged one keeps its own


def test_a_malformed_order_on_an_edit_changes_nothing(client, canned):
    r = _signup(client, "gus", canned["regular"], presented_order=SHOWN)
    h = _auth(r)
    answers = client.get("/profile/questionnaire", headers=h).json()["answers"]
    answers["small_fish"] = "b"
    put = client.put(
        "/profile/questionnaire",
        json={"answers": answers, "presented_order": {"small_fish": ["b"]}},
        headers=h,
    )
    assert put.status_code == 422
    assert client.get("/profile/questionnaire", headers=h).json()["answers"]["small_fish"] != "b"


# ── storage ──────────────────────────────────────────────────────────────────


def test_an_existing_answers_table_gains_the_column_and_keeps_its_rows(tmp_path):
    from sqlite_utils import Database

    db = Database(tmp_path / "old.db")
    db.execute(
        "CREATE TABLE questionnaire_answers (user_id INTEGER NOT NULL, version TEXT NOT NULL, "
        "key TEXT NOT NULL, value TEXT NOT NULL, answered_at TEXT NOT NULL, "
        "PRIMARY KEY (user_id, version, key))"
    )
    db.execute(
        "INSERT INTO questionnaire_answers VALUES (1, 'goals-style-1', 'small_fish', '\"a\"', 't')"
    )
    db.conn.commit()
    store.ensure_tables(db)
    store.ensure_tables(db)  # idempotent
    assert store.get_answers(db, 1) == {"small_fish": "a"}
    assert store.get_presented_order(db, 1) == {}  # never recorded, so nothing is claimed


def test_the_order_is_per_user(client, canned):
    a = _signup(client, "hal", canned["regular"], presented_order=SHOWN)
    b = _signup(client, "ivy", canned["regular"], presented_order={"small_fish": ["b", "a"]})
    db = database.get_db()
    assert store.get_presented_order(db, a.json()["user_id"]) == SHOWN
    assert store.get_presented_order(db, b.json()["user_id"]) == {"small_fish": ["b", "a"]}


def test_apply_answers_takes_the_order_directly(db_factory, tmp_path):
    db = db_factory(tmp_path / "direct.db")
    db["users"].insert(
        {"id": 7, "username": "x", "display_name": "X", "role": "beta", "daily_message_limit": 50},
        pk="id",
    )
    clean = QS.validate_answers(load_canned_answers()["explorer"])
    apply_answers(db, 7, QS, clean, presented_order={"size_interest": ["b", "a"]})
    assert store.get_presented_order(db, 7) == {"size_interest": ["b", "a"]}
