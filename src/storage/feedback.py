"""Tester feedback persistence and the operator's unread inbox."""

from sqlite_utils import Database


def create_feedback(
    db: Database, *, user_id: int, text: str, page: str, request_id: str | None = None
) -> int:
    with db.conn:
        cursor = db.execute(
            "INSERT INTO feedback (user_id, text, page, request_id) VALUES (?, ?, ?, ?)",
            [user_id, text, page, request_id],
        )
    return cursor.lastrowid


def unread_feedback(db: Database) -> list[dict]:
    return list(
        db.query(
            "SELECT f.id, f.user_id, u.username, f.text, f.page, f.request_id, f.created_at "
            "FROM feedback f JOIN users u ON u.id = f.user_id "
            "WHERE f.read_at IS NULL ORDER BY f.id DESC"
        )
    )
