"""The signup questionnaire: no account without it, and answers that stay editable.

Every database is temporary; the shipped questions are the realistic input.
"""

import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

import src.storage.database as database
from src.api.main import app
from src.auth.auth import generate_invite_code, redeem_invite_code
from src.cli.main import app as cli_app
from src.models.questionnaire import (
    DIMENSION_WEIGHT_CAP,
    AnswerError,
    OptionImage,
    Question,
    QuestionSet,
)
from src.services import questionnaire as questionnaire_service
from src.services import test_anglers as test_anglers_mod
from src.services.context import angler_profile
from src.services.questionnaire import apply_answers, load_canned_answers, load_question_set
from src.services.test_anglers import create_test_anglers, reset_test_anglers
from src.storage import angler_profile as profile_store
from src.storage import questionnaire as store
from src.storage.profile import get_user_home

OAKVILLE = {"name": "Oakville", "lat": 43.4503, "lng": -79.6842}


@pytest.fixture
def questions():
    return load_question_set()


@pytest.fixture
def canned():
    return load_canned_answers()


def _opts(*values):
    return [{"value": v, "label": v.upper()} for v in values]


def _choice(qid="water", values=("a", "b"), section="preferences"):
    return {
        "id": qid,
        "section": section,
        "kind": "choice",
        "title": "T",
        "prompt": "?",
        "options": _opts(*values),
    }


def _pair(qid="p1", dimension="orientation", **mapping):
    return {
        "id": qid,
        "section": "preferences",
        "kind": "pair",
        "title": "T",
        "prompt": "?",
        "options": _opts("a", "b"),
        "pair": {"dimension": dimension, "a_value": 0.0, "b_value": 1.0, **mapping},
    }


def _set(*qs):
    return QuestionSet(version="t1", questions=list(qs))


# ── model: what a question may be ────────────────────────────────────────────


def test_question_needs_two_distinct_options():
    with pytest.raises(ValueError):
        Question(**_choice(values=("a",)))
    with pytest.raises(ValueError):
        Question(**_choice(values=("a", "a")))


def test_home_question_takes_no_options_and_only_one_home_per_set():
    home = {"id": "home", "section": "capabilities", "kind": "home", "title": "T", "prompt": "?"}
    with pytest.raises(ValueError):
        Question(**{**home, "options": _opts("a", "b")})
    with pytest.raises(ValueError):
        _set(home, {**home, "id": "home2"})


def test_duplicate_question_ids_are_refused():
    with pytest.raises(ValueError):
        _set(_choice(), _choice())


def test_a_capability_must_offer_unknown_as_an_answer():
    with pytest.raises(ValueError, match="Unknown"):
        Question(**_choice(section="capabilities"))
    ok = _choice(section="capabilities")
    ok["options"][1]["unknown"] = True
    assert Question(**ok).options[1].unknown


def test_a_question_cannot_have_two_not_sure_options():
    bad = _choice(section="capabilities")
    for o in bad["options"]:
        o["unknown"] = True
    with pytest.raises(ValueError):
        Question(**bad)


def test_a_pair_needs_a_mapping_two_options_a_and_b_and_no_extra_not_sure():
    Question(**_pair())
    with pytest.raises(ValueError):
        Question(**{**_pair(), "pair": None})
    with pytest.raises(ValueError):
        Question(**{**_pair(), "options": _opts("x", "y")})
    with pytest.raises(ValueError):
        Question(**{**_pair(), "options": _opts("a", "b", "c")})
    bad = _pair()
    bad["options"][1]["unknown"] = True
    with pytest.raises(ValueError):
        Question(**bad)


def test_only_a_pair_takes_a_mapping_or_photo_cards():
    with pytest.raises(ValueError):
        Question(**{**_choice(), "pair": _pair()["pair"]})
    with pytest.raises(ValueError):
        Question(**{**_choice(), "presentation": "photo"})


def test_a_photo_needs_a_credit_a_licence_and_alt_text():
    full = {"src": "x.jpg", "alt": "A pond", "credit": "A. Person", "license": "CC BY 4.0"}
    assert OptionImage(**full)
    for missing in ("alt", "credit", "license", "src"):
        with pytest.raises(ValidationError):
            OptionImage(**{**full, missing: ""})
        with pytest.raises(ValidationError):
            OptionImage(**{k: v for k, v in full.items() if k != missing})
    card = _pair()
    card["presentation"] = "photo"
    card["options"][0]["image"] = full
    assert Question(**card).options[0].image.credit == "A. Person"


# ── the shipped questionnaire ────────────────────────────────────────────────


def test_shipped_questions_load_and_have_the_two_parts(questions):
    sections = {q.section for q in questions.questions}
    assert sections == {"capabilities", "preferences"}
    capability_ids = [q.id for q in questions.questions if q.section == "capabilities"]
    assert capability_ids == [
        "starting_area",
        "water_access",
        "transport",
        "travel_limit",
        "outing_time",
    ]
    # capabilities come first, so the preferences part is the second half of the flow
    ordered = [q.section for q in questions.questions]
    assert ordered == sorted(ordered, key=("capabilities", "preferences").index)


def test_every_shipped_capability_offers_unknown(questions):
    for q in questions.questions:
        if q.kind in ("choice", "multi_choice"):
            assert sum(o.unknown for o in q.options) == 1, q.id


def test_the_four_core_pairs_map_to_four_independent_dimensions(questions):
    pairs = {q.id: q.pair for q in questions.questions if q.kind == "pair"}
    assert {m.dimension for m in pairs.values()} == {
        "orientation",
        "signal:explore",
        "size_focus",
        "micro_focus",
    }
    assert len(pairs) == 4
    for m in pairs.values():
        assert (m.a_value, m.b_value, m.weight) == (0.0, 1.0, 4.0)
    # Both is a midpoint where there is a scale between two ends, and nothing where not
    assert pairs["depth_or_breadth"].both_value == 0.5
    assert pairs["familiar_or_new"].both_value == 0.5
    assert pairs["size_interest"].both_value is None
    assert pairs["small_fish"].both_value is None


def test_no_unlicensed_photo_ships_and_only_the_vibes_pair_is_photo_ready(questions):
    for q in questions.questions:
        assert all(o.image is None for o in q.options), q.id
    assert [q.id for q in questions.questions if q.presentation == "photo"] == ["familiar_or_new"]


def test_no_question_asks_for_a_favourite_species_or_a_skill_level(questions):
    text = " ".join(
        q.prompt.lower() + " ".join(o.label.lower() for o in q.options) for q in questions.questions
    )
    assert not re.search(r"favou?rite|beginner|expert|skill level|how experienced", text)


def test_a_pair_naming_a_key_no_declared_value_can_hold_is_refused_at_load(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(_set(_pair(dimension="skill_level")).model_dump_json())
    with pytest.raises(ValueError):
        load_question_set(path)
    path.write_text(_set(_pair(dimension="orientation")).model_dump_json())
    assert load_question_set(path).version == "t1"


# ── answers ──────────────────────────────────────────────────────────────────


def test_complete_answers_are_cleaned(questions, canned):
    clean = questions.validate_answers(canned["regular"])
    assert set(clean) == {q.id for q in questions.questions}


@pytest.mark.parametrize(
    "missing",
    [
        "starting_area",
        "water_access",
        "transport",
        "travel_limit",
        "outing_time",
        "depth_or_breadth",
        "familiar_or_new",
        "size_interest",
        "small_fish",
    ],
)
def test_every_question_is_required(questions, canned, missing):
    answers = {k: v for k, v in canned["regular"].items() if k != missing}
    with pytest.raises(AnswerError) as e:
        questions.validate_answers(answers)
    assert e.value.problems == {missing: "required"}


@pytest.mark.parametrize("empty", ["", None, [], {}])
def test_an_empty_answer_counts_as_unanswered(questions, canned, empty):
    with pytest.raises(AnswerError) as e:
        questions.validate_answers({**canned["regular"], "transport": empty})
    assert "transport" in e.value.problems


def test_not_sure_is_a_valid_answer_to_every_question(questions):
    answers = {}
    for q in questions.questions:
        if q.kind == "home":
            answers[q.id] = {"unknown": True}
        elif q.kind == "pair":
            answers[q.id] = "not_sure"
        elif q.kind == "multi_choice":
            answers[q.id] = [next(o.value for o in q.options if o.unknown)]
        else:
            answers[q.id] = next(o.value for o in q.options if o.unknown)
    clean = questions.validate_answers(answers)
    assert questions.home_answer(clean) is None
    assert questions.home_jurisdiction(clean) is None
    assert set(questions.declared_seeds(clean).values()) == {None}


def test_unknown_and_invalid_answers_name_each_problem(questions, canned):
    bad = {
        **canned["regular"],
        "transport": "the moon",
        "water_access": ["shore", "shore"],
        "starting_area": {"name": "x", "lat": 123, "lng": 0},
        "depth_or_breadth": "c",
        "extra": "x",
    }
    with pytest.raises(AnswerError) as e:
        questions.validate_answers(bad)
    assert set(e.value.problems) == {
        "transport",
        "water_access",
        "starting_area",
        "depth_or_breadth",
        "extra",
    }


def test_answers_must_be_an_object(questions):
    for junk in (None, [], "answers"):
        with pytest.raises(AnswerError):
            questions.validate_answers(junk)


def test_unknown_cannot_be_combined_with_another_water_access(questions, canned):
    with pytest.raises(AnswerError) as e:
        questions.validate_answers({**canned["regular"], "water_access": ["shore", "unknown"]})
    assert "cannot be combined" in e.value.problems["water_access"]


def test_home_is_rounded_to_the_area_and_its_jurisdiction_is_read_from_the_point(questions, canned):
    clean = questions.validate_answers({**canned["regular"], "starting_area": OAKVILLE})
    assert clean["starting_area"] == {
        "name": "Oakville",
        "lat": 43.45,
        "lng": -79.68,
        "jurisdiction": "CA-ON",
    }
    assert questions.home_jurisdiction(clean) == "CA-ON"


def test_a_typed_jurisdiction_is_ignored_and_read_from_the_point_instead(questions, canned):
    clean = questions.validate_answers(
        {**canned["regular"], "starting_area": {**OAKVILLE, "jurisdiction": "US-NY"}}
    )
    assert clean["starting_area"]["jurisdiction"] == "CA-ON"
    # a cleaned answer cleans again to itself, so stored answers can be shown back
    again = questions.validate_answers(
        {**canned["regular"], "starting_area": clean["starting_area"]}
    )
    assert again["starting_area"] == clean["starting_area"]


def test_a_place_no_region_covers_keeps_its_name_and_has_no_jurisdiction(questions, canned):
    nowhere = {"name": "Mid-ocean", "lat": -40.0, "lng": 100.0}
    clean = questions.validate_answers({**canned["regular"], "starting_area": nowhere})
    assert questions.home_answer(clean).name == "Mid-ocean"
    assert questions.home_jurisdiction(clean) is None


def test_a_home_without_a_name_gets_a_plain_default(questions, canned):
    clean = questions.validate_answers(
        {**canned["regular"], "starting_area": {"lat": 43.0, "lng": -79.0}}
    )
    assert clean["starting_area"]["name"] == "My starting area"


def test_usable_answers_drop_what_no_longer_fits(questions, canned):
    stale = {**canned["regular"], "transport": "teleport", "old_question": "x"}
    usable = questions.usable_answers(stale)
    assert "transport" not in usable and "old_question" not in usable
    assert usable["outing_time"] == "h1_3"
    assert questions.usable_answers(None) == {}


# ── answers → declared values ────────────────────────────────────────────────


def _all(questions, **overrides):
    base = {
        "starting_area": OAKVILLE,
        "water_access": ["shore"],
        "transport": "car",
        "travel_limit": "m30",
        "outing_time": "h1_3",
        "depth_or_breadth": "not_sure",
        "familiar_or_new": "not_sure",
        "size_interest": "not_sure",
        "small_fish": "not_sure",
    }
    return questions.validate_answers({**base, **overrides})


def test_a_clear_choice_seeds_its_end_at_weight_four(questions):
    seeds = questions.declared_seeds(
        _all(
            questions, depth_or_breadth="a", familiar_or_new="b", size_interest="b", small_fish="a"
        )
    )
    assert seeds == {
        "orientation": (0.0, 4.0),
        "signal:explore": (1.0, 4.0),
        "size_focus": (1.0, 4.0),
        "micro_focus": (0.0, 4.0),
    }


def test_both_is_the_midpoint_at_weight_one_for_orientation_and_explore_only(questions):
    seeds = questions.declared_seeds(
        _all(
            questions,
            depth_or_breadth="both",
            familiar_or_new="both",
            size_interest="both",
            small_fish="both",
        )
    )
    assert seeds == {
        "orientation": (0.5, 1.0),
        "signal:explore": (0.5, 1.0),
        "size_focus": None,
        "micro_focus": None,
    }


def test_not_sure_seeds_nothing_and_both_is_not_the_same_as_not_sure(questions):
    nothing = questions.declared_seeds(_all(questions))
    assert set(nothing) == {"orientation", "signal:explore", "size_focus", "micro_focus"}
    assert set(nothing.values()) == {None}
    assert questions.declared_seeds(_all(questions, depth_or_breadth="both"))["orientation"]


def test_the_weight_on_one_dimension_is_capped_for_the_whole_questionnaire():
    qs = _set(
        _pair("p1", "orientation"),
        _pair("p2", "orientation"),
        _pair("p3", "orientation", weight=5.0),
    )
    clean = qs.validate_answers({"p1": "a", "p2": "b", "p3": "b"})
    value, weight = qs.declared_seeds(clean)["orientation"]
    assert weight == DIMENSION_WEIGHT_CAP == 6.0
    assert value == pytest.approx((0 * 4 + 1 * 4 + 1 * 5) / 13, abs=1e-3)
    # a pair answered Not sure adds nothing, so the others still count in full
    clean = qs.validate_answers({"p1": "a", "p2": "not_sure", "p3": "not_sure"})
    assert qs.declared_seeds(clean)["orientation"] == (0.0, 4.0)


# ── storage ──────────────────────────────────────────────────────────────────


def test_migration_creates_the_answers_table(db):
    assert "questionnaire_answers" in db.table_names()
    assert 33 in database.applied_migrations(db)


def test_answers_are_stored_per_user(db):
    store.save_answers(db, 1, "v1", {"transport": "car", "water_access": ["a", "b"]})
    store.save_answers(db, 2, "v1", {"transport": "walk"})
    assert store.get_answers(db, 1) == {"transport": "car", "water_access": ["a", "b"]}
    assert store.get_answers(db, 2) == {"transport": "walk"}
    assert store.get_answers(db, 3) == {}


def test_a_second_save_in_one_version_replaces_the_first(db):
    store.save_answers(db, 1, "v1", {"transport": "car"})
    store.save_answers(db, 1, "v1", {"transport": "walk"})
    assert store.get_answers(db, 1, "v1") == {"transport": "walk"}


def test_each_save_gets_the_next_answer_version_and_the_old_ones_stay(db):
    assert store.next_version(db, 7, "q1") == "q1"
    store.save_answers(db, 7, "q1", {"transport": "car"})
    assert store.next_version(db, 7, "q1") == "q1.r2"
    store.save_answers(db, 7, "q1.r2", {"transport": "walk"})
    assert store.next_version(db, 7, "q1") == "q1.r3"
    assert store.list_versions(db, 7) == ["q1", "q1.r2"]
    assert store.get_answers(db, 7) == {"transport": "walk"}  # the newest counts
    assert store.get_answers(db, 7, "q1") == {"transport": "car"}  # the first stays on record
    assert store.list_versions(db, 8) == [] and store.next_version(db, 8, "q1") == "q1"


# ── the one account path ─────────────────────────────────────────────────────


def _user_count(db):
    return db.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def _declared(db, uid):
    return {
        k: v["declared"] for k, v in profile_store.get_values(db, uid).items() if "declared" in v
    }


def test_signup_stores_answers_home_and_declared_style_with_the_account(db, questions, canned):
    code = generate_invite_code(db)
    got = redeem_invite_code(db, code, "ann", questions=questions, answers=canned["pond"])
    assert got["success"], got
    uid = got["user_id"]
    assert store.get_answers(db, uid)["transport"] == "unknown"
    assert store.list_versions(db, uid) == ["goals-style-1"]
    home, jurisdiction = get_user_home(db, uid)
    assert (home.name, jurisdiction) == ("Burlington, ON", "CA-ON")
    declared = _declared(db, uid)
    assert set(declared) == {"orientation", "signal:explore", "size_focus", "micro_focus"}
    assert (declared["orientation"].value, declared["orientation"].weight) == (0.5, 1.0)
    assert (declared["size_focus"].value, declared["size_focus"].weight) == (1.0, 4.0)
    assert not any(v.is_override for v in declared.values())  # starting values fade


def test_signup_with_every_answer_not_sure_still_makes_an_account(db, questions):
    answers = {
        "starting_area": {"unknown": True},
        "water_access": ["unknown"],
        "transport": "unknown",
        "travel_limit": "unknown",
        "outing_time": "unknown",
        "depth_or_breadth": "not_sure",
        "familiar_or_new": "not_sure",
        "size_interest": "not_sure",
        "small_fish": "not_sure",
    }
    got = redeem_invite_code(
        db, generate_invite_code(db), "ann", questions=questions, answers=answers
    )
    assert got["success"], got
    assert get_user_home(db, got["user_id"]) is None
    assert _declared(db, got["user_id"]) == {}
    assert store.get_answers(db, got["user_id"])["small_fish"] == "not_sure"


def test_the_declared_style_reaches_the_angler_profile(db, questions, canned):
    got = redeem_invite_code(
        db, generate_invite_code(db), "cleo", questions=questions, answers=canned["explorer"]
    )
    profile = angler_profile(db, user_id=got["user_id"])
    assert profile.orientation.declared.value == 1.0
    assert profile.signals["explore"].declared.value == 1.0
    assert profile.signals["explore"].value > 0.5  # blended toward the answer
    assert profile.size_focus.declared is None  # Not sure left no row


def test_incomplete_answers_make_no_account_and_keep_the_invite(db, questions, canned):
    before = _user_count(db)
    code = generate_invite_code(db)
    answers = {k: v for k, v in canned["regular"].items() if k != "small_fish"}
    got = redeem_invite_code(db, code, "ann", questions=questions, answers=answers)
    assert got["success"] is False
    assert got["problems"] == {"small_fish": "required"}
    assert _user_count(db) == before
    again = redeem_invite_code(db, code, "ann", questions=questions, answers=canned["regular"])
    assert again["success"], "a refused attempt must not spend the invite code"


def test_answers_are_a_required_argument():
    with pytest.raises(TypeError):
        redeem_invite_code(None, "CODE", "ann")


@pytest.mark.parametrize(
    "target",
    [
        "src.auth.auth.answer_store.save_answers",
        "src.services.questionnaire.profile_store.set_declared",
    ],
)
def test_a_failure_while_writing_leaves_no_account_answers_or_declared_rows(
    db, questions, canned, monkeypatch, target
):
    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(target, boom)
    before = _user_count(db)
    code = generate_invite_code(db)
    with pytest.raises(RuntimeError):
        redeem_invite_code(db, code, "ann", questions=questions, answers=canned["regular"])
    assert _user_count(db) == before
    assert db.execute("SELECT COUNT(*) FROM questionnaire_answers").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM angler_profile_values").fetchone()[0] == 0
    row = db.execute(
        "SELECT is_active, used_by FROM invite_codes WHERE code = ?", [code]
    ).fetchone()
    assert tuple(row) == (1, None)


def test_a_failure_after_the_invite_is_spent_undoes_the_whole_account(
    db, questions, canned, monkeypatch
):
    def boom(*a, **k):
        raise RuntimeError("no session")

    monkeypatch.setattr("src.auth.auth.create_session", boom)
    before = _user_count(db)
    code = generate_invite_code(db)
    with pytest.raises(RuntimeError):
        redeem_invite_code(db, code, "ann", questions=questions, answers=canned["explorer"])
    assert _user_count(db) == before
    assert db.execute("SELECT COUNT(*) FROM questionnaire_answers").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM angler_profile_values").fetchone()[0] == 0
    assert tuple(
        db.execute("SELECT is_active, used_by FROM invite_codes WHERE code = ?", [code]).fetchone()
    ) == (1, None)


def test_only_the_auth_module_inserts_users():
    """No hidden account path: outside auth.py and the schema file, nothing writes a user row."""
    root = Path(__file__).resolve().parents[1] / "src"
    allowed = {root / "auth" / "auth.py", root / "storage" / "database.py"}
    pattern = re.compile(
        r"""\[["']users["']\]\s*\.\s*(insert|upsert)|INSERT\s+(OR\s+\w+\s+)?INTO\s+users""", re.I
    )
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if p not in allowed and pattern.search(p.read_text())
    ]
    assert offenders == []


def test_signup_is_the_only_route_that_makes_accounts():
    names = {r.path for r in app.routes if hasattr(r, "path")}
    suspicious = {p for p in names if re.search(r"signup|register|skip|later|account", p, re.I)}
    assert suspicious == {"/auth/signup"}


def test_the_questionnaire_has_no_skip_or_set_later_option_anywhere(questions):
    for q in questions.questions:
        assert not re.search(
            r"skip|later|decide", q.prompt + " ".join(o.label for o in q.options), re.I
        )


# ── editing answers later ────────────────────────────────────────────────────


def _signed_up(db, questions, canned, name="ann", kind="regular"):
    got = redeem_invite_code(
        db, generate_invite_code(db), name, questions=questions, answers=canned[kind]
    )
    assert got["success"], got
    return got["user_id"]


def test_an_edit_is_a_new_answer_version_and_updates_the_declared_values(db, questions, canned):
    uid = _signed_up(db, questions, canned)
    assert _declared(db, uid)["signal:explore"].value == 0.0
    edited = {**canned["regular"], "familiar_or_new": "b", "starting_area": OAKVILLE}
    out = apply_answers(db, uid, questions, questions.validate_answers(edited))
    assert out["version"] == "goals-style-1.r2"
    assert store.list_versions(db, uid) == ["goals-style-1", "goals-style-1.r2"]
    assert store.get_answers(db, uid)["familiar_or_new"] == "b"
    assert store.get_answers(db, uid, "goals-style-1")["familiar_or_new"] == "a"
    assert out["declared"]["signal:explore"]["status"] == "set"
    assert _declared(db, uid)["signal:explore"].value == 1.0
    assert _declared(db, uid)["signal:explore"].is_override is False
    assert get_user_home(db, uid)[0].name == "Oakville"


def test_an_edit_does_not_double_the_weight_or_restart_the_fade_of_an_unchanged_answer(
    db, questions, canned
):
    uid = _signed_up(db, questions, canned)
    before = _declared(db, uid)["orientation"]
    out = apply_answers(db, uid, questions, questions.validate_answers(canned["regular"]))
    after = _declared(db, uid)["orientation"]
    assert out["declared"]["orientation"]["status"] == "unchanged"
    assert (after.value, after.weight, after.updated_at) == (
        before.value,
        before.weight,
        before.updated_at,
    )
    again = apply_answers(db, uid, questions, questions.validate_answers(canned["regular"]))
    assert _declared(db, uid)["orientation"].weight == 4.0
    assert again["version"] == "goals-style-1.r3"


def test_changing_an_answer_to_not_sure_removes_the_seed_it_wrote(db, questions, canned):
    uid = _signed_up(db, questions, canned)
    assert "size_focus" in _declared(db, uid)
    edited = {**canned["regular"], "size_interest": "not_sure"}
    out = apply_answers(db, uid, questions, questions.validate_answers(edited))
    assert out["declared"]["size_focus"]["status"] == "cleared"
    assert "size_focus" not in _declared(db, uid)
    # and a Both on a pair where Both is not a midpoint also seeds nothing
    out = apply_answers(
        db, uid, questions, questions.validate_answers({**edited, "small_fish": "both"})
    )
    assert out["declared"]["micro_focus"]["status"] == "none"


def test_a_slider_override_survives_an_answer_and_is_reported(db, questions, canned):
    uid = _signed_up(db, questions, canned)
    profile_store.set_declared(db, uid, "signal:explore", 0.9, 3.0, is_override=True)
    edited = {**canned["regular"], "familiar_or_new": "a"}
    out = apply_answers(db, uid, questions, questions.validate_answers(edited))
    assert out["declared"]["signal:explore"]["status"] == "kept_override"
    row = _declared(db, uid)["signal:explore"]
    assert (row.value, row.is_override) == (0.9, True)


def test_changing_to_not_sure_on_the_starting_area_clears_the_home(db, questions, canned):
    uid = _signed_up(db, questions, canned)
    assert get_user_home(db, uid)[0] is not None
    out = apply_answers(
        db,
        uid,
        questions,
        questions.validate_answers({**canned["regular"], "starting_area": {"unknown": True}}),
    )
    assert out["home"] is None
    assert get_user_home(db, uid) is None


def test_an_edit_that_fails_part_way_changes_nothing(db, questions, canned, monkeypatch):
    uid = _signed_up(db, questions, canned)
    answers_before = store.get_answers(db, uid)
    declared_before = {k: (v.value, v.weight) for k, v in _declared(db, uid).items()}
    home_before = get_user_home(db, uid)

    real = profile_store.set_declared

    def fail_on_second(*a, **k):
        if a[2] == "signal:explore":
            raise RuntimeError("disk full")
        return real(*a, **k)

    monkeypatch.setattr(questionnaire_service.profile_store, "set_declared", fail_on_second)
    edited = {
        **canned["regular"],
        "starting_area": OAKVILLE,
        "depth_or_breadth": "b",
        "familiar_or_new": "b",
    }
    with pytest.raises(RuntimeError):
        apply_answers(db, uid, questions, questions.validate_answers(edited))
    assert store.get_answers(db, uid) == answers_before
    assert store.list_versions(db, uid) == ["goals-style-1"]
    assert {k: (v.value, v.weight) for k, v in _declared(db, uid).items()} == declared_before
    assert get_user_home(db, uid) == home_before


def test_one_users_edit_never_touches_another(db, questions, canned):
    ann = _signed_up(db, questions, canned, "ann", "regular")
    bob = _signed_up(db, questions, canned, "bob", "explorer")
    bob_before = (store.get_answers(db, bob), {k: v.value for k, v in _declared(db, bob).items()})
    apply_answers(
        db,
        ann,
        questions,
        questions.validate_answers({**canned["regular"], "familiar_or_new": "b"}),
    )
    assert (
        store.get_answers(db, bob),
        {k: v.value for k, v in _declared(db, bob).items()},
    ) == bob_before
    assert store.list_versions(db, bob) == ["goals-style-1"]


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path, monkeypatch, migrated_template_db):
    shutil.copy(migrated_template_db, tmp_path / "api.db")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "api.db")
    monkeypatch.setattr(app, "dependency_overrides", {})
    return TestClient(app)


def _signup(client, code, username, answers, **extra):
    body = {"code": code, "username": username, **extra}
    if answers is not None:
        body["answers"] = answers
    return client.post("/auth/signup", json=body)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_questions_route_serves_the_real_list(client):
    r = client.get("/onboarding/questions")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == "goals-style-1"
    assert [q["id"] for q in body["questions"]][0] == "starting_area"
    assert "stand_in" not in body
    assert [q["kind"] for q in body["questions"]].count("pair") == 4


def test_an_unreadable_question_set_closes_signup_instead_of_opening_it(
    client, monkeypatch, canned, tmp_path
):
    missing = tmp_path / "gone.json"
    monkeypatch.setattr(questionnaire_service, "QUESTIONS_PATH", missing)
    assert client.get("/onboarding/questions").status_code == 503
    code = generate_invite_code(database.get_db())
    assert _signup(client, code, "ann", canned["regular"]).status_code == 503
    assert _user_count(database.get_db()) == 1  # nobody signed up; only the seeded admin


def test_signup_without_answers_is_422_and_makes_no_account(client):
    db = database.get_db()
    code = generate_invite_code(db)
    for answers in (None, {}):
        r = _signup(client, code, "ann", answers)
        assert r.status_code == 422, r.text
    assert _user_count(db) == 1


def test_signup_with_one_answer_missing_names_it(client, canned):
    db = database.get_db()
    code = generate_invite_code(db)
    partial = {k: v for k, v in canned["explorer"].items() if k != "outing_time"}
    r = _signup(client, code, "bob", partial)
    assert r.status_code == 422
    assert r.json()["detail"]["problems"] == {"outing_time": "required"}
    assert _user_count(db) == 1


def test_complete_signup_creates_the_account_and_the_token_works(client, canned):
    db = database.get_db()
    code = generate_invite_code(db)
    r = _signup(client, code, "cleo", canned["explorer"], display_name="Cleo")
    assert r.status_code == 200, r.text
    got = r.json()
    me = client.get("/auth/me", headers=_auth(got["token"]))
    assert me.status_code == 200 and me.json()["username"] == "cleo"
    assert store.get_answers(db, got["user_id"])["transport"] == "car"
    assert get_user_home(db, got["user_id"])[0].name == "Guelph, ON"
    profile = client.get("/profile", headers=_auth(got["token"])).json()
    assert profile["orientation"]["declared"]["value"] == 1.0
    assert profile["orientation"]["declared"]["is_override"] is False


def _account(client, canned, name, kind="regular"):
    code = generate_invite_code(database.get_db())
    r = _signup(client, code, name, canned[kind])
    assert r.status_code == 200, r.text
    return r.json()


def test_questionnaire_routes_need_a_token(client):
    assert client.get("/profile/questionnaire").status_code == 401
    assert client.put("/profile/questionnaire", json={"answers": {}}).status_code == 401


def test_settings_shows_the_current_answers_and_a_save_updates_them(client, canned):
    acct = _account(client, canned, "ann")
    h = _auth(acct["token"])
    got = client.get("/profile/questionnaire", headers=h).json()
    assert got["version"] == "goals-style-1" and got["unanswered"] == []
    assert got["answers"]["familiar_or_new"] == "a"
    assert got["answers"]["starting_area"]["jurisdiction"] == "CA-ON"

    edited = {**got["answers"], "familiar_or_new": "b", "small_fish": "b"}
    r = client.put("/profile/questionnaire", json={"answers": edited}, headers=h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["version"] == "goals-style-1.r2"
    assert out["declared"]["signal:explore"] == {"status": "set", "value": 1.0, "weight": 4.0}
    assert out["declared"]["micro_focus"]["status"] == "set"
    assert out["declared"]["orientation"]["status"] == "unchanged"
    after = client.get("/profile/questionnaire", headers=h).json()
    assert after["version"] == "goals-style-1.r2"
    assert after["answers"]["familiar_or_new"] == "b"
    profile = client.get("/profile", headers=h).json()
    assert profile["signals"]["explore"]["declared"]["value"] == 1.0


def test_a_save_must_answer_every_question_and_changes_nothing_when_it_does_not(client, canned):
    acct = _account(client, canned, "ann")
    h = _auth(acct["token"])
    current = client.get("/profile/questionnaire", headers=h).json()["answers"]
    partial = {k: v for k, v in current.items() if k != "transport"}
    r = client.put("/profile/questionnaire", json={"answers": partial}, headers=h)
    assert r.status_code == 422
    assert r.json()["detail"]["problems"] == {"transport": "required"}
    assert client.put("/profile/questionnaire", json={}, headers=h).status_code == 422
    assert store.list_versions(database.get_db(), acct["user_id"]) == ["goals-style-1"]


def test_not_sure_is_accepted_when_changing_answers(client, canned):
    acct = _account(client, canned, "ann")
    h = _auth(acct["token"])
    current = client.get("/profile/questionnaire", headers=h).json()["answers"]
    unsure = {**current, "transport": "unknown", "size_interest": "not_sure"}
    r = client.put("/profile/questionnaire", json={"answers": unsure}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["declared"]["size_focus"]["status"] == "cleared"


def test_an_account_that_predates_the_questionnaire_is_asked_everything(client):
    db = database.get_db()
    uid = db["users"].insert({"username": "oldtimer", "role": "beta"}).last_pk
    from src.auth.auth import create_session

    token = create_session(db, uid)
    got = client.get("/profile/questionnaire", headers=_auth(token)).json()
    assert got["version"] is None and got["answers"] == {}
    assert len(got["unanswered"]) == len(got["questions"])


def test_one_user_cannot_read_or_change_another_users_answers(client, canned):
    ann = _account(client, canned, "ann", "regular")
    bob = _account(client, canned, "bob", "explorer")
    seen = client.get("/profile/questionnaire", headers=_auth(bob["token"])).json()
    assert seen["answers"]["transport"] == "car" and seen["answers"]["travel_limit"] == "m60"
    assert seen["answers"]["starting_area"]["name"] == "Guelph, ON"
    edited = {**seen["answers"], "travel_limit": "m15"}
    client.put("/profile/questionnaire", json={"answers": edited}, headers=_auth(bob["token"]))
    ann_now = client.get("/profile/questionnaire", headers=_auth(ann["token"])).json()
    assert ann_now["answers"]["travel_limit"] == "m30"
    assert ann_now["version"] == "goals-style-1"


# ── test anglers ─────────────────────────────────────────────────────────────


def test_test_anglers_go_through_the_real_signup_function(db, questions, canned, monkeypatch):
    calls = []
    real = test_anglers_mod.redeem_invite_code

    def spy(*a, **k):
        calls.append(a[2])
        return real(*a, **k)

    monkeypatch.setattr(test_anglers_mod, "redeem_invite_code", spy)
    results = create_test_anglers(db, questions, canned)
    assert calls == ["test_regular", "test_explorer", "test_pond"]
    assert all(r["created"] for r in results)
    for r in results:
        assert store.get_answers(db, r["user_id"]) != {}
        assert get_user_home(db, r["user_id"])[0] is not None


def test_creating_twice_leaves_the_existing_angler_alone(db, questions, canned):
    first = create_test_anglers(db, questions, canned)
    second = create_test_anglers(db, questions, canned)
    assert not any(r["created"] for r in second)
    assert [r["user_id"] for r in first] == [r["user_id"] for r in second]


def test_canned_answers_that_do_not_fit_make_no_account_and_leave_no_invite(db, questions):
    before = _user_count(db)
    invites = db["invite_codes"].count
    results = create_test_anglers(db, questions, {"broken": {"transport": "car"}})
    assert results[0]["created"] is False and results[0]["error"]
    assert _user_count(db) == before
    assert db["invite_codes"].count == invites


def test_reset_removes_only_test_anglers_and_their_rows(db, questions, canned):
    real = redeem_invite_code(
        db, generate_invite_code(db), "testregular", questions=questions, answers=canned["regular"]
    )
    made = create_test_anglers(db, questions, canned)
    ids = [r["user_id"] for r in made]
    removed = reset_test_anglers(db)
    assert removed["users"] == 3
    assert removed["questionnaire_answers"] == len(questions.questions) * 3
    assert removed["angler_profile_values"] > 0
    for uid in ids:
        assert db.execute("SELECT 1 FROM users WHERE id = ?", [uid]).fetchone() is None
    assert (
        db.execute("SELECT 1 FROM user_sessions WHERE user_id IN (?, ?, ?)", ids).fetchone() is None
    )
    # a real tester whose name merely resembles a test angler, and the admin, survive
    assert db.execute("SELECT 1 FROM users WHERE id = ?", [real["user_id"]]).fetchone()
    assert store.get_answers(db, real["user_id"]) != {}
    assert _declared(db, real["user_id"])
    assert db.execute("SELECT 1 FROM users WHERE id = 1").fetchone()
    assert reset_test_anglers(db) == {}


# ── CLI ──────────────────────────────────────────────────────────────────────


def test_cli_creates_then_resets_test_anglers(tmp_path, monkeypatch, migrated_template_db):
    shutil.copy(migrated_template_db, tmp_path / "cli.db")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "cli.db")
    runner = CliRunner()
    made = runner.invoke(cli_app, ["create-test-anglers"])
    assert made.exit_code == 0, made.output
    for name in ("test_regular", "test_explorer", "test_pond"):
        assert name in made.output
    db = database.get_db()
    assert _user_count(db) == 4
    gone = runner.invoke(cli_app, ["reset-test-anglers"])
    assert gone.exit_code == 0, gone.output
    assert _user_count(database.get_db()) == 1
