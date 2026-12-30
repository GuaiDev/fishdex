"""Tests for system prompt assembly: every input is read for one user from the database."""

import pytest

from src.agent.system_prompt import assemble, prompt_inputs
from src.models.profile import Location
from src.storage.profile import set_user_home
from tests.test_angler_profile import trip

TEMPLATE = "# Test template\n\nThis is the persona prompt."
GUELPH = Location(name="Guelph, ON", lat=43.55, lng=-80.25)
KAMLOOPS = Location(name="Kamloops, BC", lat=50.67, lng=-120.33)


def _user(db, user_id, username):
    db["users"].insert({"id": user_id, "username": username}, pk="id", replace=True)


def test_guelph_user_sees_guelph_and_ontario(db):
    _user(db, 5, "guelph_angler")
    set_user_home(db, 5, GUELPH, "CA-ON")

    out = assemble(TEMPLATE, db, 5)

    assert "## Your angler" in out
    assert "Guelph, ON" in out
    assert "Home jurisdiction: CA-ON" in out
    assert "## Active jurisdiction" in out
    assert "## Recent trips" not in out


def test_home_and_jurisdiction_follow_the_user(db):
    _user(db, 5, "guelph_angler")
    _user(db, 6, "bc_angler")
    set_user_home(db, 5, GUELPH, "CA-ON")
    set_user_home(db, 6, KAMLOOPS, "CA-BC")

    out = assemble(TEMPLATE, db, 6)

    assert "Kamloops, BC" in out and "Home jurisdiction: CA-BC" in out
    assert "Guelph" not in out


def test_user_with_no_home_gets_the_deploy_default(db, monkeypatch):
    _user(db, 7, "newcomer")
    monkeypatch.setenv("FISHDEX_DEFAULT_JURISDICTION", "CA-BC")

    inputs = prompt_inputs(db, 7)
    out = assemble(TEMPLATE, db, 7)

    assert inputs.home_location is None
    assert inputs.jurisdiction.code == "CA-BC"
    assert "- Home: (not set)" in out


def test_jurisdiction_without_coordinates_is_kept(db):
    _user(db, 8, "bc_angler")
    set_user_home(db, 8, None, "CA-BC")

    inputs = prompt_inputs(db, 8)

    assert inputs.home_location is None
    assert inputs.jurisdiction.code == "CA-BC"


def test_unknown_jurisdiction_carries_disclaimer(db):
    _user(db, 9, "florida_angler")
    set_user_home(db, 9, None, "US-FL")

    out = assemble(TEMPLATE, db, 9)

    assert "don't recognize" in out.lower()
    assert "US-FL" in out


def test_prompt_never_reads_the_profile_file_or_trips_table(db, monkeypatch):
    import src.storage.profile as profile_mod

    def boom(*args, **kwargs):
        raise AssertionError("legacy profile file read")

    monkeypatch.setattr(profile_mod, "load_profile", boom)
    _user(db, 5, "guelph_angler")
    set_user_home(db, 5, GUELPH, "CA-ON")

    assert "Guelph" in assemble(TEMPLATE, db, 5)


@pytest.mark.parametrize("user_id", [1, 2])
def test_any_user_id_is_treated_alike(db, user_id):
    _user(db, user_id, f"u{user_id}")
    set_user_home(db, user_id, GUELPH, "CA-ON")
    assert "Guelph, ON" in assemble(TEMPLATE, db, user_id)


def test_assemble_parts_keeps_the_template_apart_from_per_user_text(db):
    from src.agent.system_prompt import assemble_parts

    _user(db, 5, "guelph_angler")
    set_user_home(db, 5, GUELPH, "CA-ON")

    stable, per_user = assemble_parts(TEMPLATE, db, 5)

    assert stable == TEMPLATE.rstrip()
    assert TEMPLATE not in per_user
    assert "Guelph" in per_user
    assert stable + "\n" + per_user == assemble(TEMPLATE, db, 5)


def _log_style(db, user_id, style):
    for i in range(1 if style == "unknown" else 12):
        lat = 43.0 + i * 0.3 if style == "explorer" else 43.0
        trip(db, user_id, f"2025-06-{i + 1:02d}", lat, -79.0)


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("explorer", "try new water"),
        ("regular", "go back to the same water"),
        ("unknown", "Style is not known yet"),
    ],
)
def test_chat_prompt_carries_gated_style_without_jurisdiction(db, style, expected):
    _log_style(db, 1, style)
    set_user_home(db, 1, KAMLOOPS, "CA-BC")

    out = assemble(TEMPLATE, db, 1)

    style_text = out.split("### Angler style", 1)[1].split("## Active jurisdiction", 1)[0]
    assert expected in style_text
    assert "answered directly, with this style left out" in style_text
    assert "Style never changes the facts shown or any conservation rule" in style_text
    for banned in ("Ontario", "Canada", "MNRF", "CA-ON", "CA-BC", "Kamloops", "province"):
        assert banned not in style_text
    if style == "unknown":
        assert "scouting" not in style_text and "controlled step" not in style_text


def test_chat_style_is_scoped_to_each_user(db):
    _log_style(db, 1, "explorer")
    _log_style(db, 2, "regular")

    assert "try new water" in assemble(TEMPLATE, db, 1)
    assert "go back to the same water" in assemble(TEMPLATE, db, 2)
    assert "Style is not known yet" in assemble(TEMPLATE, db, 3)


@pytest.mark.parametrize("style", ["explorer", "regular", "unknown"])
def test_chat_style_preserves_listed_species_targeting_refusal(db, monkeypatch, style):
    from src.agent import tools
    from src.agent.system_prompt import load_template
    from src.models.context import ContextField, SpeciesContext

    _log_style(db, 1, style)
    monkeypatch.setattr(tools, "get_db", lambda: db)
    monkeypatch.setattr(
        tools,
        "describe_species",
        lambda db, name: SpeciesContext(
            species=name,
            habitat_note=ContextField.inferred("cool headwater streams"),
            sar_alert=True,
            status_known_listed=True,
            sar_reason="Listed: Endangered.",
        ),
    )

    prompt = assemble(load_template(), db, 1)
    result = tools.execute_tool("describe_species", {"species": "Redside Dace"}, user_id=1)

    assert "### Angler style" in prompt
    assert "Before advice about targeting any species: `describe_species`" in prompt
    assert "Where it says targeting guidance is withheld" in prompt
    assert "Style never changes the facts shown or any conservation rule" in prompt
    assert "Do not suggest how to target" in result
    assert "Listed: Endangered." in result
