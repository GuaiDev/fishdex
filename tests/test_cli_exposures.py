from pathlib import Path

from typer.testing import CliRunner

from src.cli.main import app
from src.storage.exposures import record_exposure


def test_exposures_command_prints_shown_and_visited_counts(db, monkeypatch):
    import src.storage.database as database

    database_path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    monkeypatch.setattr(database, "DB_PATH", database_path)
    db.execute("INSERT INTO users(id, username, role) VALUES (42, 'angler', 'beta')")
    record_exposure(db, 42, "map_spots", ["spot-1", "spot-2"], [1, 2])
    db.execute(
        "INSERT INTO spots(spot_id, kind, jurisdiction, lat, lng, title, tier, "
        "structure_type, built_at) VALUES ('spot-1', 'river_mouth', 'CA-ON', 43.5, -79.7, "
        "'Mouth', 1, 'mouth', '2026-01-01')"
    )
    db.execute("INSERT INTO sessions(id, user_id, date) VALUES (42, 42, '2026-01-02')")
    db.execute(
        "INSERT INTO stops(id, session_id, user_id, location_text, lat, lng, created_at) "
        "VALUES (42, 42, 42, 'Mouth', 43.5, -79.7, '2026-01-03T00:00:00')"
    )
    db.execute("UPDATE exposures SET shown_at = '2026-01-02T00:00:00' WHERE user_id = 42")
    db.conn.commit()

    result = CliRunner().invoke(app, ["exposures", "--user", "angler"])
    assert result.exit_code == 0, result.output
    assert "2 shown, 1 visited within 300 m" in result.output
