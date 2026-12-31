"""Loads the questionnaire and applies a person's answers to what the app knows about them.

`apply_answers` is the one place answers become stored state. Signup and the settings
screen both call it, so what a new account starts with and what an edit changes are the
same rules:

  * the whole set of answers is stored as a new answer version (the first save keeps the
    questionnaire's own version label; each later save is `<version>.r<n>`);
  * the starting area becomes the user's home (or clears it, if they are not sure);
  * each pair answer is written to its profile dimension through the existing declared
    value path as a *starting value that fades* (`is_override=False`), never as an
    override. A settings slider override is left alone and reported as kept; a "Not sure"
    removes a seed an earlier answer had written. A value that did not change is not
    rewritten, so re-saving the same answers does not restart its fading.
"""

import json
import math
from pathlib import Path
from typing import Any

from sqlite_utils import Database

from src.models.questionnaire import QuestionSet
from src.storage import angler_profile as profile_store
from src.storage import questionnaire as answer_store
from src.storage.profile import set_user_home

QUESTIONS_PATH = Path("data/questionnaire/questions.json")
CANNED_ANSWERS_PATH = Path("data/questionnaire/test_anglers.json")


def load_question_set(path: Path | None = None) -> QuestionSet:
    """The questions, checked against the profile: a pair that names a dimension no
    declared value can be written to is refused here, at load, not at someone's signup."""
    qs = QuestionSet.model_validate_json((path or QUESTIONS_PATH).read_text())
    for q in qs.questions:
        if q.pair is not None:
            profile_store.validate_key(q.pair.dimension)
    return qs


def load_canned_answers(path: Path | None = None) -> dict[str, dict]:
    """Canned answers per test-angler type (regular, explorer, pond)."""
    return json.loads((path or CANNED_ANSWERS_PATH).read_text())["anglers"]


def apply_answers(
    db: Database,
    user_id: int,
    qs: QuestionSet,
    clean: dict[str, Any],
    *,
    presented_order: dict[str, list[str]] | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Store validated answers, set the home they name and update the declared values.

    `clean` must come from `qs.validate_answers`, and `presented_order` (when given) from
    `qs.validate_presented_order`: the order each pair was shown in, stored with its
    answer. A pair the client did not show this time keeps the order it was answered under
    when its answer is unchanged. Returns what happened:
    `{"version": str, "home": {...} | None, "declared": {key: {"status", "value", "weight"}}}`
    where status is `set`, `unchanged`, `cleared`, `kept_override` or `none`.

    With `commit=False` nothing is committed, so signup can make the answers part of the
    same unit as the account; with the default, a failure part-way rolls everything back.
    """
    seeds = qs.declared_seeds(clean)
    for key in seeds:
        profile_store.validate_key(key)  # before any write
    profile_store.ensure_tables(db)
    declared: dict[str, dict[str, Any]] = {}
    try:
        previous = answer_store.latest_version(db, user_id)
        version = answer_store.next_version(db, user_id, qs.version)
        orders = _orders_to_store(db, user_id, qs, clean, presented_order or {}, previous)
        answer_store.save_answers(db, user_id, version, clean, presented_order=orders, commit=False)
        if qs.home_question() is not None:
            set_user_home(
                db, user_id, qs.home_answer(clean), qs.home_jurisdiction(clean), commit=False
            )
        stored = profile_store.get_values(db, user_id)
        for key, seed in seeds.items():
            current = stored.get(key, {}).get("declared")
            if current is not None and current.is_override:
                declared[key] = {
                    "status": "kept_override",
                    "value": current.value,
                    "weight": current.weight,
                }
            elif seed is None:
                if current is not None:
                    profile_store.clear_declared(db, user_id, key, commit=False)
                declared[key] = {
                    "status": "none" if current is None else "cleared",
                    "value": None,
                    "weight": None,
                }
            else:
                value, weight = seed
                same = (
                    current is not None
                    and math.isclose(current.value, value, abs_tol=1e-6)
                    and math.isclose(current.weight, weight, abs_tol=1e-6)
                )
                if not same:
                    profile_store.set_declared(db, user_id, key, value, weight, commit=False)
                declared[key] = {
                    "status": "unchanged" if same else "set",
                    "value": value,
                    "weight": weight,
                }
        if commit:
            db.conn.commit()
    except Exception:
        if commit:
            db.conn.rollback()
        raise
    home = qs.home_answer(clean)
    return {
        "version": version,
        "home": None
        if home is None
        else {"name": home.name, "jurisdiction": qs.home_jurisdiction(clean)},
        "declared": declared,
    }


def _orders_to_store(
    db: Database,
    user_id: int,
    qs: QuestionSet,
    clean: dict[str, Any],
    given: dict[str, list[str]],
    previous: str | None,
) -> dict[str, list[str]]:
    """The order to record for each pair: what the client showed, else the order the same
    answer was first given under. An answer that changed with no order shown has none."""
    orders = dict(given)
    if previous is None:
        return orders
    earlier_answers = answer_store.get_answers(db, user_id, previous)
    earlier_orders = answer_store.get_presented_order(db, user_id, previous)
    for q in qs.questions:
        if (
            q.kind == "pair"
            and q.id not in orders
            and q.id in earlier_orders
            and earlier_answers.get(q.id) == clean[q.id]
        ):
            orders[q.id] = earlier_orders[q.id]
    return orders
