from pathlib import Path

import pytest
from typer.testing import CliRunner

import src.cli.main as cli
import src.services.stretch_anchors as anchors
import src.storage.database as database
import src.storage.profile as profile


@pytest.mark.raw_db
@pytest.mark.parametrize("skip_spots", [False, True])
def test_build_anchors_initializes_schema_before_building(tmp_path, monkeypatch, skip_spots):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "fresh.db")
    monkeypatch.setattr(profile, "PROFILE_PATH", tmp_path / "no_profile.json")
    calls = []

    def build_anchors(db, curation, **kwargs):
        assert database.pending_migrations(db) == []
        db.execute("SELECT * FROM stretch_anchors LIMIT 1").fetchall()
        calls.append(("anchors", curation))

    def build_spots(db, curation):
        calls.append(("spots", curation))

    monkeypatch.setattr(anchors, "build_anchors", build_anchors)
    monkeypatch.setattr("src.services.stretches.load_curation", lambda path: None)
    monkeypatch.setattr("src.services.stretches.resolve_lake_shapes", lambda curation: None)
    monkeypatch.setattr(cli, "_build_spots", build_spots)
    monkeypatch.setattr(cli, "_print_anchor_report", lambda report: None)
    monkeypatch.setattr(cli, "_print_spot_report", lambda report: None)
    curation = tmp_path / "curation.toml"
    args = ["build-anchors", "--curation", str(curation)]
    if skip_spots:
        args.append("--skip-spots")

    result = CliRunner().invoke(cli.app, args)

    assert result.exit_code == 0, result.output or repr(result.exception)
    expected = [("anchors", Path(curation))]
    if not skip_spots:
        expected.append(("spots", Path(curation)))
    assert calls == expected


@pytest.mark.raw_db
@pytest.mark.parametrize("lakes, warned", [(None, True), ({"lake": object()}, False)])
def test_build_anchors_warns_when_lake_outlines_are_unavailable(
    tmp_path, monkeypatch, lakes, warned
):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "fresh.db")
    monkeypatch.setattr(profile, "PROFILE_PATH", tmp_path / "no_profile.json")
    monkeypatch.setattr(anchors, "build_anchors", lambda db, curation, **kwargs: None)
    monkeypatch.setattr("src.services.stretches.load_curation", lambda path: None)
    monkeypatch.setattr("src.services.stretches.resolve_lake_shapes", lambda curation: lakes)
    monkeypatch.setattr(cli, "_print_anchor_report", lambda report: None)

    result = CliRunner().invoke(
        cli.app, ["build-anchors", "--curation", str(tmp_path / "c.toml"), "--skip-spots"]
    )

    assert result.exit_code == 0, result.output or repr(result.exception)
    assert ("Lake outlines were not available" in result.output) is warned
