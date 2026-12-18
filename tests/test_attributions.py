"""Registered sources and iNaturalist observer credits in public output."""

from fastapi.testclient import TestClient

from src.api.main import app
from src.jurisdictions.registry import all_plugins
from src.models.context import Place, PlaceContext, Provenance, ProvenanceKind
from src.services.attributions import attributions
from src.services.context.render import render_place_context
from src.services.context.slices import build_records
from src.services.spot_card import build_spot_card
from src.storage.species_ranges import upsert_species_ranges
from tests.test_spot_card import inat, junction, species_row

client = TestClient(app)


def test_every_registered_plugin_source_appears_with_its_licence_and_url():
    entries = {entry.name: entry for entry in attributions()}
    for plugin in all_plugins():
        for key, spec in plugin.sources.items():
            if spec.status == "disabled":
                continue
            name = f"{plugin.name}: {(spec.label or key).replace('_', ' ')}"
            assert name in entries, f"{plugin.code} source {key} is not credited"
            entry = entries[name]
            assert entry.licence == spec.licence and entry.licence
            assert entry.url == spec.url
            if spec.status == "implemented":
                assert entry.url


def test_planned_sources_are_listed_without_claiming_their_data_is_served():
    entries = {entry.name: entry for entry in attributions()}
    planned = entries["British Columbia: species ranges"]
    assert planned.licence == "Licence not yet confirmed (no data served)"
    assert planned.url is None
    assert planned.used_for.startswith("Planned; no data served.")
    assert entries["British Columbia: FISS stocking"].licence


def test_ontario_compilation_asserts_no_licence_of_its_own():
    entry = next(a for a in attributions() if a.name == "Ontario: species ranges")
    assert "MIT" not in entry.licence
    assert "COSEWIC" in entry.licence and entry.url.startswith("https://www.canada.ca/")


def test_every_entry_has_a_licence_and_the_global_sources_are_named():
    entries = attributions()
    assert all(a.licence for a in entries)
    names = {a.name for a in entries}
    assert {
        "iNaturalist",
        "GBIF",
        "OpenStreetMap",
        "Open-Meteo",
        "Water Survey of Canada",
        "Wikimedia Commons",
    } <= names
    osm = next(a for a in entries if a.name == "OpenStreetMap")
    assert "ODbL" in osm.licence
    assert all(a.url for a in entries if not a.used_for.startswith("Planned;"))


def test_ebird_is_listed_only_when_bird_rows_are_served(tmp_path):
    from sqlite_utils import Database

    db = Database(tmp_path / "x.db")
    assert "eBird" not in {a.name for a in attributions(db)}
    db["bird_observations"].insert({"id": 1, "species": "Osprey"})
    assert "eBird" in {a.name for a in attributions(db)}


def test_the_attributions_endpoint_is_open_and_lists_sources(tmp_path, monkeypatch):
    import src.storage.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "t.db")
    res = client.get("/attributions")
    assert res.status_code == 200
    names = [s["name"] for s in res.json()["sources"]]
    assert "iNaturalist" in names and "OpenStreetMap" in names


def test_describe_names_the_observer():
    prov = Provenance(
        kind=ProvenanceKind.RECORD,
        source="iNaturalist",
        date="2024-06-03",
        observer="fishy_jo",
    )
    assert prov.describe() == "iNaturalist, by fishy_jo, 2024-06-03"


def _know_creek_chub(db):
    upsert_species_ranges(
        db, [species_row("Creek Chub", "Semotilus atromaculatus", sara_status="Not at Risk")]
    )


def test_a_card_record_line_names_its_observer_and_links_to_them(db):
    _know_creek_chub(db)
    inat(
        db,
        "Semotilus atromaculatus",
        "Creek Chub",
        observer="fishy jo",
        uri="https://www.inaturalist.org/observations/42",
    )
    card = build_spot_card(db, junction())
    line = card.might_find.species[0]
    assert line.observer == "fishy jo"
    assert line.observer_url == "https://www.inaturalist.org/people/fishy%20jo"
    assert "record_url" not in line.model_dump()
    assert "by fishy jo" in line.cite
    assert line.cite.count("fishy jo") == 1
    assert "http" not in line.cite


def test_a_record_without_an_observer_gets_no_credit(db):
    _know_creek_chub(db)
    inat(db, "Semotilus atromaculatus", "Creek Chub")
    line = build_spot_card(db, junction()).might_find.species[0]
    assert line.observer is None and line.observer_url is None


def test_place_record_line_keeps_the_observer_profile_link(db):
    _know_creek_chub(db)
    inat(
        db,
        "Semotilus atromaculatus",
        "Creek Chub",
        observer="fishy jo",
        uri="https://www.inaturalist.org/observations/42",
    )
    place = Place(query="Creek", lat=43.5, lng=-79.6, radius_km=5)
    records = build_records(db, place, user_id=1, with_piscivore=False)
    output = render_place_context(PlaceContext(place=place, records=records))
    assert "Semotilus atromaculatus" in output
    assert "by fishy jo (https://www.inaturalist.org/people/fishy%20jo)" in output
