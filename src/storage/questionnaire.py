"""Per-user storage for questionnaire answers.

One row per (user, answer version, question). Every query filters on user_id.

An *answer version* is a label, not a counter column: signup writes the questionnaire's
own version (`goals-style-1`), and each later save from settings writes a whole new set
under `<questionnaire version>.r<n>` (`goals-style-1.r2`, ...). Old versions are kept, so
what a person first said stays on record next to what they say now; the newest version is
the one that counts. A user row with no answers means the account predates the
questionnaire, and nothing is invented for it.
"""

import json
from datetime import UTC, datetime
from typing import Any

from sqlite_utils import Database

TABLE = "questionnaire_answers"


def ensure_tables(db: Database) -> None:
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            user_id     INTEGER NOT NULL,
            version     TEXT NOT NULL,
            key         TEXT NOT NULL,
            value       TEXT NOT NULL,
            answered_at TEXT NOT NULL,
            PRIMARY KEY (user_id, version, key)
        )
    """)
    db.conn.commit()


def save_answers(
    db: Database, user_id: int, version: str, answers: dict[str, Any], *, commit: bool = True
) -> None:
    """Store one user's answers for an answer version, replacing any earlier ones in it.

    `commit=False` leaves the transaction open so a caller can write the answers, the home
    and the declared values as one unit and roll all of it back together.
    """
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for key, value in answers.items():
        db.execute(
            f"INSERT OR REPLACE INTO {TABLE} (user_id, version, key, value, answered_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [user_id, version, key, json.dumps(value), now],
        )
    if commit:
        db.conn.commit()


def list_versions(db: Database, user_id: int) -> list[str]:
    """This user's answer versions, oldest first."""
    rows = db.execute(
        f"SELECT version FROM {TABLE} WHERE user_id = ? GROUP BY version "
        "ORDER BY MIN(answered_at), MIN(rowid)",
        [user_id],
    ).fetchall()
    return [r[0] for r in rows]


def next_version(db: Database, user_id: int, questionnaire_version: str) -> str:
    """The label for this user's next save: the bare questionnaire version the first time,
    then `<questionnaire version>.r<n>` where n counts the saves so far plus one."""
    count = len(list_versions(db, user_id))
    return questionnaire_version if count == 0 else f"{questionnaire_version}.r{count + 1}"


def latest_version(db: Database, user_id: int) -> str | None:
    row = db.execute(
        f"SELECT version FROM {TABLE} WHERE user_id = ? ORDER BY answered_at DESC, rowid DESC",
        [user_id],
    ).fetchone()
    return row[0] if row else None


def get_answers(db: Database, user_id: int, version: str | None = None) -> dict[str, Any]:
    """A user's answers keyed by question id; the newest version when none is named."""
    if version is None:
        version = latest_version(db, user_id)
        if version is None:
            return {}
    rows = db.execute(
        f"SELECT key, value FROM {TABLE} WHERE user_id = ? AND version = ?", [user_id, version]
    ).fetchall()
    return {k: json.loads(v) for k, v in rows}
