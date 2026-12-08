"""The attributions page: every source in use is credited; iNaturalist lines name the observer."""

from fastapi.testclient import TestClient

from src.api.main import app
from src.jurisdictions.registry import get_plugin
from src.models.context import Provenance, ProvenanceKind
from src.services.attributions import SERVED_JURISDICTIONS, attributions
from src.services.spot_card import build_spot_card
from src.storage.species_ranges import upsert_species_ranges
from tests.test_spot_card import inat, junction, species_row

client = TestClient(app)


def test_every_served_plugin_source_appears_with_a_licence_and_url():
    listed = {a.name for a in attributions()}
    for code in SERVED_JURISDICTIONS:
        plugin = get_plugin(code)
        for key, spec in plugin.sources.items():
            if spec.status != "implemented":
                continue
            matches = [
                a for a in attributions() if a.name == f"{plugin.name}: {key.replace('_', ' ')}"
            ]
            assert matches, f"{code} source {key} is served but not credited"
            entry = matches[0]
            assert entry.licence, f"{code} {key} has no licence"
            if not spec.own_work:
                assert entry.url, f"{code} {key} has no URL"
    assert listed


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
    assert all(a.url for a in entries if a.name in names - {"Ontario: species ranges"})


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
    assert line.record_url == "https://www.inaturalist.org/observations/42"
    assert "by fishy jo" in line.cite


def test_a_record_without_an_observer_gets_no_credit(db):
    _know_creek_chub(db)
    inat(db, "Semotilus atromaculatus", "Creek Chub")
    line = build_spot_card(db, junction()).might_find.species[0]
    assert line.observer is None and line.observer_url is None
