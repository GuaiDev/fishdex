"""Private, consistent SQLite exports of the personal-table allowlist."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from src.storage.ownership import TABLE_OWNERSHIP, _quote


def export_users(source: Path, out: Path) -> dict[str, int]:
    """Export all accounts to a new SQLite file, without copying shared data.

    A read transaction includes committed WAL rows and gives every table the same
    snapshot. Unknown tables fail closed (excluded). Existing paths, including
    the live database and symlinks, are never overwritten. Photos are separate.
    """
    source = source.resolve(strict=True)
    personal = {name for name, owner in TABLE_OWNERSHIP.items() if owner == "personal"}
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as src:
        src.execute("BEGIN")
        schemas = list(src.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"))
        tables = {name: sql for name, sql in schemas if name in personal}
        if "users" not in tables:
            raise ValueError("Source is not an initialized FishDex database (users missing)")
        fd = os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with closing(sqlite3.connect(out)) as dest, dest:
                for name, sql in sorted(tables.items()):
                    if name != "sqlite_sequence":
                        dest.execute(sql)
                counts = {}
                for name in sorted(tables):
                    quoted = _quote(name)
                    if name == "sqlite_sequence":
                        # Shared-table sequence values do not belong in this export.
                        dest.execute("DELETE FROM sqlite_sequence")
                        rows = [
                            r
                            for r in src.execute("SELECT * FROM sqlite_sequence")
                            if r[0] in tables
                        ]
                        dest.executemany("INSERT INTO sqlite_sequence VALUES (?, ?)", rows)
                        counts[name] = len(rows)
                        continue
                    cursor = src.execute(f"SELECT * FROM {quoted}")
                    placeholders = ", ".join("?" for _ in cursor.description)
                    dest.executemany(f"INSERT INTO {quoted} VALUES ({placeholders})", cursor)
                    counts[name] = dest.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
                for name, sql in src.execute(
                    "SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
                ):
                    if name in tables:
                        dest.execute(sql)
            return counts
        except BaseException:
            out.unlink(missing_ok=True)
            raise
