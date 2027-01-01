"""Photo-import batches and items. Every statement is bound to the owner's user_id.

A batch is one sitting of "start my collection from photos"; an item is one selected
photo in it. Rows here are working state: only what the angler accepts at commit
becomes a catch, and the rest is deleted with its file.
"""

import json
from typing import Any

from sqlite_utils.db import Database


def _rows(db: Database, sql: str, params: list) -> list[dict[str, Any]]:
    cursor = db.execute(sql, params)
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


def create_batch(
    db: Database,
    *,
    user_id: int,
    processing_mode: str,
    use_location: bool,
    consent_version: str,
    jurisdiction: str | None,
) -> int:
    return (
        db["photo_import_batches"]
        .insert(
            {
                "user_id": user_id,
                "processing_mode": processing_mode,
                "use_location": int(use_location),
                "consent_version": consent_version,
                "jurisdiction": jurisdiction,
            }
        )
        .last_pk
    )  # type: ignore[return-value]


def get_batch(db: Database, user_id: int, batch_id: int) -> dict[str, Any] | None:
    rows = _rows(
        db,
        "SELECT * FROM photo_import_batches WHERE id = ? AND user_id = ?",
        [batch_id, user_id],
    )
    return rows[0] if rows else None


def set_batch_state(
    db: Database, user_id: int, batch_id: int, state: str, session_id: int | None = None
) -> None:
    db.execute(
        "UPDATE photo_import_batches SET state = ?, session_id = ?, finished_at = datetime('now') "
        "WHERE id = ? AND user_id = ?",
        [state, session_id, batch_id, user_id],
    )
    db.conn.commit()


def list_items(db: Database, user_id: int, batch_id: int) -> list[dict[str, Any]]:
    items = _rows(
        db,
        "SELECT * FROM photo_import_items WHERE batch_id = ? AND user_id = ? ORDER BY id",
        [batch_id, user_id],
    )
    for item in items:
        item["suggestion"] = json.loads(item["suggestion"]) if item.get("suggestion") else None
    return items


def insert_item(db: Database, *, user_id: int, batch_id: int, **fields: Any) -> int:
    if isinstance(fields.get("suggestion"), (dict, list)):
        fields["suggestion"] = json.dumps(fields["suggestion"])
    return (
        db["photo_import_items"]
        .insert({"user_id": user_id, "batch_id": batch_id, **fields})
        .last_pk
    )  # type: ignore[return-value]


def find_duplicate(db: Database, user_id: int, batch_id: int, sha256: str) -> int | None:
    """An earlier item with identical bytes: live in this batch, or already in the collection."""
    rows = db.execute(
        "SELECT id FROM photo_import_items WHERE user_id = ? AND sha256 = ? "
        "AND ((batch_id = ? AND state = 'review') OR state = 'accepted') ORDER BY id LIMIT 1",
        [user_id, sha256, batch_id],
    ).fetchall()
    return rows[0][0] if rows else None


def set_item_state(
    db: Database,
    user_id: int,
    item_id: int,
    state: str,
    *,
    catch_id: int | None = None,
    drop_photo: bool = False,
) -> None:
    if drop_photo:
        db.execute(
            "UPDATE photo_import_items SET state = ?, photo_path = NULL, photo_url = NULL, "
            "lat = NULL, lng = NULL WHERE id = ? AND user_id = ?",
            [state, item_id, user_id],
        )
    else:
        db.execute(
            "UPDATE photo_import_items SET state = ?, catch_id = ? WHERE id = ? AND user_id = ?",
            [state, catch_id, item_id, user_id],
        )


def import_photo_paths(db: Database, user_id: int, photo_url: str) -> list[str]:
    """Disk paths of this owner's import photos at a URL (for the owner-only photo route)."""
    return [
        r[0]
        for r in db.execute(
            "SELECT photo_path FROM photo_import_items "
            "WHERE user_id = ? AND photo_url = ? AND photo_path IS NOT NULL",
            [user_id, photo_url],
        ).fetchall()
    ]
