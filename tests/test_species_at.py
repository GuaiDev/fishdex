"""What fish can be here: the two groups, the safety rules and the harbour-mouth cases.

Every test builds a small world by hand (one river running west to the lake along 43.55 N,
with a curated lake mouth at its east end) and checks the answer by construction. The
two negative cases the feature exists for are walleye and black bullhead at a harbour
mouth: neither may ever appear, however the records around them look.
"""

import json
import shutil
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.models.gbif_observation import GBIFObservation
from src.models.observation import Observation
from src.models.species_at import SpeciesAtResponse
from src.services import species_interest, species_traits
from src.services.context import assemblage, render
from src.services.context.assemblage import is_locality_level, species_at
from src.services.species_at import build_species_at
from src.storage import angler_profile as profile_store
from src.storage.gbif_observations import upsert_gbif_observations
from src.storage.observations import upsert_observations
from src.storage.species_ranges import upsert_species_ranges
from tests.test_new_to_you import catch
from tests.test_spot_card import species_row

TODAY = date(2026, 12, 27)
BUILT = "2026-12-01T00:00:00+00:00"

# The river runs along 43.55 N from -79.90 to its mouth at -79.58; 0.1 degree of
# longitude is about 8 km here.
LAT = 43.55
MOUTH_END = -79.58
RIVER = [[-79.90, LAT], [MOUTH_END, LAT]]
MOUTH_TAP = (43.5502, -79.5808)  # on the river, at the harbour
RIVER_TAP = (43.5502, -79.80)  # 17.6 km upriver of the mouth: plain river
LAKE_PIN = (43.545, -79.5775)  # the curated lake-mouth pin, a little offshore

FISH = {
    "pike": ("Esox lucius", "Northern Pike"),
    "sucker": ("Catostomus commersonii", "White Sucker"),
    "walleye": ("Sander vitreus", "Walleye"),
    "bullhead": ("Ameiurus melas", "Black Bullhead"),
    "dace": ("Clinostomus elongatus", "Redside Dace"),
    "chub": ("Nocomis biguttatus", "Hornyhead Chub"),
    "laketrout": ("Salvelinus namaycush", "Lake Trout"),
    "sauger": ("Sander canadensis", "Sauger"),
    "creekchub": ("Semotilus atromaculatus", "Creek Chub"),
    "darter": ("Etheostoma caeruleum", "Rainbow Darter"),
    "bass": ("Micropterus dolomieu", "Smallmouth Bass"),
    "chinook": ("Oncorhynchus tshawytscha", "Chinook Salmon"),  # not in the species file
}
_ids = iter(range(1, 100_000))


@pytest.fixture
def db(db_factory, tmp_path):
    db = db_factory(tmp_path / "species_at.db")
    upsert_species_ranges(
        db,
        [
            species_row(
                FISH[k][1], FISH[k][0], **({"sara_status": "Endangered"} if k == "dace" else {})
            )
            for k in FISH
            if k != "chinook"
        ],
    )
    _world(db)
    return db


def _world(db):
    """One river, its curated stretch, its lake mouth, and its water-body row."""
    db["fishing_stretches"].insert(
        {
            "stretch_id": "credit-lower",
            "name": "Lower Credit",
            "river": "Credit River",
            "region": "Lake Ontario",
            "jurisdiction": "CA-ON",
            "length_km": 26.0,
            "segment_count": 1,
            "geometry_geojson": json.dumps({"type": "LineString", "coordinates": RIVER}),
            "bbox_min_lng": -79.90,
            "bbox_min_lat": LAT,
            "bbox_max_lng": MOUTH_END,
            "bbox_max_lat": LAT,
            "centroid_lat": LAT,
            "centroid_lng": -79.74,
            "sort_order": 0,
            "source": "test",
            "built_at": BUILT,
        }
    )
    db["stretch_segment_lines"].insert(
        {
            "ogf_id": 1,
            "stretch_id": "credit-lower",
            "jurisdiction": "CA-ON",
            "name": "Credit River",
            "geometry_geojson": json.dumps({"type": "LineString", "coordinates": RIVER}),
        }
    )
    db["stretch_anchors"].insert(
        {
            "anchor_id": "credit-lower:lake_mouth:1",
            "stretch_id": "credit-lower",
            "jurisdiction": "CA-ON",
            "anchor_type": "lake_mouth",
            "name": "Lake Ontario",
            "lat": LAKE_PIN[0],
            "lng": LAKE_PIN[1],
            "source": "curated",
            "source_ref": "curation:credit-lower",
            "attributes_json": "{}",
            "built_at": BUILT,
        }
    )
    db["water_bodies"].insert(
        {
            "water_body_id": "river:credit-river",
            "jurisdiction": "CA-ON",
            "name": "Credit River",
            "name_source": "curated",
            "type": "river",
            "geometry_source": "stretch_union",
            "built_at": BUILT,
        }
    )


def inat(
    db, key, when, lat, lng, observer="alice", observer_id=1, obscured=False, grade="research"
):
    sci, common = FISH[key]
    upsert_observations(
        db,
        [
            Observation(
                observation_id=next(_ids),
                species=sci,
                common_name=common,
                lat=lat,
                lng=lng,
                observed_on=date.fromisoformat(when),
                quality_grade=grade,
                observer=observer,
                observer_id=observer_id,
                jurisdiction="CA-ON",
                is_obscured=obscured,
                geoprivacy="obscured" if obscured else "open",
            )
        ],
    )


def gbif(db, key, when, lat, lng, unc=None, protocol=None, event=None, by=None, dataset="ROM"):
    sci, common = FISH[key]
    upsert_gbif_observations(
        db,
        [
            GBIFObservation(
                gbif_key=next(_ids),
                species=sci,
                common_name=common,
                taxon_key=1,
                lat=lat,
                lng=lng,
                observed_on=date.fromisoformat(when) if when else None,
                dataset_name=dataset,
                basis_of_record="MATERIAL_SAMPLE",
                coordinate_uncertainty_m=unc,
                sampling_protocol=protocol,
                event_id=event,
                recorded_by=by,
                jurisdiction="CA-ON",
            )
        ],
    )


def names(group):
    return [s.name for s in group.species]


def listed(resp: SpeciesAtResponse) -> set[str]:
    return {s.name for g in resp.groups for s in g.species}


# Fish this angler has caught that are never recorded in the world above.
ELSEWHERE = [
    "walleye", "lake trout", "brook trout", "brown trout", "channel catfish",
    "yellow perch", "rock bass", "black crappie", "bowfin", "freshwater drum",
]  # fmt: skip

NEAR = (43.5511, -79.5890)  # about 800 m up the river from the harbour tap, a precise spot


# ── the harbour-mouth cases the feature exists for ───────────────────────────


def test_walleye_and_black_bullhead_never_appear_at_the_harbour_mouth(db):
    """The FishAI failure: both are in the species file and in the province, neither is here.

    Walleye and black bullhead are recorded, but only far away or only as vague old
    locality records. Fish that really are recorded here are still listed.
    """
    gbif(db, "walleye", "2012-07-01", 43.43, -79.45)  # about 17 km away, precise
    gbif(db, "bullhead", "2014-06-01", 43.60, -79.30)  # about 25 km away, precise
    gbif(db, "walleye", "1927-06-01", 43.55, -79.5833)  # "Port Credit": a rounded old specimen
    gbif(db, "bullhead", "1927-06-01", 43.55, -79.5833)
    inat(db, "pike", "2025-05-01", *NEAR)
    gbif(db, "sucker", "2016-05-30", *NEAR, protocol="seine", event="e1")

    resp = build_species_at(db, *MOUTH_TAP)

    assert resp.place.water_class == "river_mouth"
    assert listed(resp) == {"White Sucker", "Northern Pike"}
    assert "Walleye" not in listed(resp)
    assert "Black Bullhead" not in listed(resp)
    assert names(resp.groups[0]) == ["White Sucker"]  # a survey: here
    assert names(resp.groups[1]) == ["Northern Pike"]  # one sighting: possibly here


def test_walleye_recorded_on_this_water_is_still_listed_by_its_record_alone(db):
    """The rule is records, not a blacklist: a precise recent walleye on the water counts."""
    gbif(db, "walleye", "2020-05-01", *NEAR, protocol="electrofisher", event="e9")
    assert "Walleye" in listed(build_species_at(db, *MOUTH_TAP))


def test_old_locality_records_support_nothing(db):
    """1920s museum specimens "from Port Credit" would list sauger, lake trout and cisco."""
    for key in ("sauger", "laketrout", "walleye", "pike"):
        gbif(db, key, "1927-06-01", 43.55, -79.5833)  # whole arc-minute, no uncertainty
    gbif(db, "sucker", "1927-06-01", 43.5511, -79.5890)  # precise, but pre-1980: history
    resp = build_species_at(db, *MOUTH_TAP)
    assert listed(resp) == set()
    assert resp.empty_text == render.SPECIES_AT_NO_FISH


def test_a_precise_record_before_the_cutoff_is_history_not_evidence(db):
    gbif(db, "sucker", f"{assemblage.HISTORICAL_CUTOFF_YEAR - 1}-06-01", *NEAR)
    gbif(db, "pike", f"{assemblage.HISTORICAL_CUTOFF_YEAR}-06-01", *NEAR)
    assert listed(build_species_at(db, *MOUTH_TAP)) == {"Northern Pike"}


# ── the location-precision rule ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "lat, lng, unc, obscured, expected",
    [
        (43.55, -79.5833, None, False, True),  # 43°33′ N, 79°35′ W exactly: a place name
        (43.55, -79.58, None, False, True),  # two decimals
        (43.5512, -79.5821, None, False, False),  # a real point
        (43.5512, -79.5821, 5000.0, False, True),  # stated uncertainty over 1 km
        (43.5512, -79.5821, 50.0, False, False),  # stated and small
        (43.55, -79.5833, 30.0, False, False),  # rounded, but the publisher vouches for it
        (43.5512, -79.5821, None, True, True),  # iNaturalist geoprivacy
        (43.55, -79.5890, None, False, False),  # only one coordinate is coarse
    ],
)
def test_locality_level_records(lat, lng, unc, obscured, expected):
    assert is_locality_level(lat, lng, unc, obscured) is expected


def test_obscured_and_vague_records_are_counted_but_never_listed(db):
    inat(db, "pike", "2025-05-01", *NEAR, obscured=True)
    gbif(db, "sucker", "2020-05-01", *NEAR, unc=8000.0)
    resp = build_species_at(db, *MOUTH_TAP)
    assert listed(resp) == set()
    assert render.IMPRECISE_NOTE in resp.notes


def test_only_research_grade_inaturalist_records_count(db):
    inat(db, "pike", "2025-05-01", *NEAR, grade="needs_id")
    inat(db, "bass", "2025-05-01", *NEAR, grade="casual")
    assert listed(build_species_at(db, *MOUTH_TAP)) == set()


# ── the two tiers ────────────────────────────────────────────────────────────


def test_here_is_a_survey_or_two_independent_visits_in_recent_years(db):
    gbif(db, "sucker", "2018-06-01", *NEAR, protocol="seine", event="e1")  # a survey
    inat(db, "pike", "2025-05-01", *NEAR, observer_id=1)  # two observers, two days
    inat(db, "pike", "2025-06-01", *NEAR, observer_id=2, observer="bob")
    inat(db, "bass", "2025-05-01", *NEAR, observer_id=1)  # one observer, one day, twice
    inat(db, "bass", "2025-05-01", *NEAR, observer_id=1)
    inat(db, "creekchub", "2025-05-01", *NEAR)  # one sighting
    resp = species_at(db, *MOUTH_TAP, today=TODAY)
    assert {g.common for g in resp.here} == {"White Sucker", "Northern Pike"}
    assert {g.common for g in resp.possibly} == {"Smallmouth Bass", "Creek Chub"}


def test_an_older_record_after_the_cutoff_is_possibly_here_never_here(db):
    gbif(db, "sucker", "2002-06-01", *NEAR, protocol="seine", event="old")
    resp = species_at(db, *MOUTH_TAP, today=TODAY)
    assert resp.here == []
    assert [g.common for g in resp.possibly] == ["White Sucker"]


def test_there_are_exactly_two_groups_in_order_and_no_percentages(db):
    gbif(db, "sucker", "2018-06-01", *NEAR, protocol="seine", event="e1")
    resp = build_species_at(db, *MOUTH_TAP)
    assert [g.key for g in resp.groups] == ["here", "possibly_here"]
    assert [g.title for g in resp.groups] == ["Here", "Possibly here"]
    text = json.dumps(resp.model_dump())
    for banned in ("%", "likely", "probab", "hot ", "best ", "guarantee", "productive"):
        assert banned not in text.lower(), banned
    with pytest.raises(ValueError):
        SpeciesAtResponse(**{**resp.model_dump(), "groups": resp.model_dump()["groups"][:1]})


def test_every_listed_fish_carries_the_record_that_put_it_there(db):
    inat(db, "pike", "2025-05-01", *NEAR, observer="alice", observer_id=1)
    inat(db, "pike", "2025-06-01", *NEAR, observer="bob", observer_id=2)
    fish = build_species_at(db, *MOUTH_TAP).groups[0].species[0]
    assert fish.name == "Northern Pike" and fish.scientific_name == "Esox lucius"
    assert "iNaturalist" in fish.cite and fish.date and fish.evidence == "sighting"
    assert fish.observer and fish.observer_url.startswith("https://www.inaturalist.org/people/")


# ── the hidden safety checks ─────────────────────────────────────────────────


def test_a_listed_species_is_never_named_and_the_care_message_shows(db):
    gbif(db, "dace", "2020-05-01", *NEAR, protocol="electrofisher", event="e2")
    gbif(db, "sucker", "2020-05-01", *NEAR, protocol="electrofisher", event="e2")
    resp = build_species_at(db, *MOUTH_TAP)
    assert listed(resp) == {"White Sucker"}
    assert render.CARE_MESSAGE in resp.notes and render.PROTECTED_NOTE in resp.notes
    assert "Redside" not in json.dumps(resp.model_dump())


def test_a_listed_species_is_withheld_even_when_only_old_vague_records_exist(db):
    gbif(db, "dace", "1927-06-01", 43.55, -79.5833)
    assert render.CARE_MESSAGE in build_species_at(db, *MOUTH_TAP).notes


def test_a_species_that_is_not_in_the_status_file_is_not_named(db):
    gbif(db, "chinook", "2016-05-30", *NEAR, protocol="fyke net", event="e3")
    resp = build_species_at(db, *MOUTH_TAP)
    assert listed(resp) == set()
    assert render.STATUS_MISSING_NOTE in resp.notes


def test_with_no_status_file_for_the_jurisdiction_no_fish_are_named(db):
    db["species_ranges"].delete_where()
    gbif(db, "sucker", "2020-05-01", *NEAR, protocol="seine", event="e1")
    resp = build_species_at(db, *MOUTH_TAP)
    assert listed(resp) == set()
    assert resp.empty_key == "status_unavailable"
    assert resp.empty_text == render.STATUS_MISSING_MESSAGE


def test_a_fish_that_does_not_fit_the_water_is_ruled_out_but_never_shown_as_such(db):
    """Hornyhead chub is a creek and river fish; at a harbour it is dropped without a word."""
    gbif(db, "chub", "2016-05-30", *NEAR, protocol="seine", event="e4")
    gbif(db, "sucker", "2016-05-30", *NEAR, protocol="seine", event="e4")
    mouth = build_species_at(db, *MOUTH_TAP)
    assert listed(mouth) == {"White Sucker"}
    assert "chub" not in json.dumps(mouth.model_dump()).lower()
    assert species_at(db, *MOUTH_TAP, today=TODAY).ruled_out == 1


def test_the_trait_table_covers_the_species_file_and_marks_itself_unverified():
    import csv
    from pathlib import Path

    traits = list(csv.DictReader(open(species_traits.TRAITS_PATH, encoding="utf-8")))
    species = json.load(open(Path("data/processed/ontario_species_ranges.json")))
    assert {t["scientific_name"] for t in traits} >= {s["scientific_name"] for s in species}
    assert {t["basis"] for t in traits} == {"inference"}
    assert all(t["source"] for t in traits)


def test_the_trait_rules():
    assert species_traits.ruled_out_of("Salvelinus namaycush", "Lake Trout", "creek")
    assert not species_traits.ruled_out_of("Salvelinus namaycush", "Lake Trout", "river_mouth")
    assert species_traits.ruled_out_of("Rhinichthys atratulus", "Blacknose Dace", "river_mouth")
    assert not species_traits.ruled_out_of("Rhinichthys atratulus", "Blacknose Dace", "stream")
    assert species_traits.ruled_out_of("Esox masquinongy × Esox lucius", "Tiger Muskie", "river")
    assert not species_traits.ruled_out_of("Sander vitreus", "Walleye", "river_mouth")
    assert not species_traits.ruled_out_of("Not a fish", None, "creek")  # unknown: never ruled out


# ── what water is it, and which records are on it ────────────────────────────


def test_water_classes(db):
    assert assemblage.classify_water(db, *MOUTH_TAP).water_class == "river_mouth"
    far = assemblage.classify_water(db, *RIVER_TAP)
    assert (far.water_class, far.name, far.basis) == ("river", "Credit River", "stretch_line")
    shore = assemblage.classify_water(db, 43.5455, -79.5775)  # beside the curated lake pin
    assert (shore.water_class, shore.lake) == ("great_lake_nearshore", "Lake Ontario")
    assert assemblage.classify_water(db, 43.50, -79.70).water_class is None  # dry land


def test_a_tap_with_no_mapped_water_says_so_and_names_no_fish(db):
    gbif(db, "sucker", "2020-05-01", 43.50, -79.70, protocol="seine", event="e1")
    resp = build_species_at(db, 43.50, -79.70)
    assert resp.empty_key == "not_on_water"
    assert resp.empty_text == render.SPECIES_AT_NOT_ON_WATER
    assert listed(resp) == set()


def test_on_a_river_only_records_on_that_river_within_its_reach_count(db):
    on_river = (43.5503, -79.78)  # 1.6 km upriver of the tap: on the line
    off_river = (43.5700, -79.80)  # 2.2 km north of the line: another water
    too_far = (43.5503, -79.60)  # 16 km downriver: beyond a river's reach
    for pt, key in ((on_river, "sucker"), (off_river, "pike"), (too_far, "bass")):
        gbif(db, key, "2020-05-01", *pt, protocol="seine", event=f"ev-{key}")
    assert listed(build_species_at(db, *RIVER_TAP)) == {"White Sucker"}


def test_the_reach_of_a_creek_is_shorter_than_a_rivers(db):
    db["water_bodies"].update("river:credit-river", {"type": "creek", "name": "Credit River"})
    mid = (43.5503, -79.72)  # 6.4 km upriver of the tap
    gbif(db, "sucker", "2020-05-01", *mid, protocol="seine", event="e1")
    assert listed(build_species_at(db, *(43.5502, -79.80))) == set()  # creek reach: 5 km
    db["water_bodies"].update("river:credit-river", {"type": "river"})
    assert listed(build_species_at(db, *(43.5502, -79.80))) == {"White Sucker"}  # river: 10 km


def test_a_hydro_network_reach_follows_connected_segments_only(db):
    """Segments joined by shared nodes are one water; a disjoint one beside it is not."""

    def segment(ogf_id, lng0, lng1, lat=43.60, kind="Stream", start=None, end=None):
        lats, lngs = [lat, lat], [lng0, lng1]
        db["stream_segments"].insert(
            {
                "ogf_id": ogf_id,
                "name": "Unnamed Brook",
                "watercourse_type": kind,
                "length_m": abs(lng1 - lng0) * 80_600,
                "geom_wkt": f"LINESTRING({lng0} {lat}, {lng1} {lat})",
                "start_node": start or f"{lng0},{lat}",
                "end_node": end or f"{lng1},{lat}",
                "jurisdiction": "CA-ON",
                "min_lon": min(lngs),
                "max_lon": max(lngs),
                "min_lat": min(lats),
                "max_lat": max(lats),
                "centroid_lat": lat,
                "centroid_lng": (lng0 + lng1) / 2,
            }
        )

    segment(10, -79.800, -79.790)
    segment(11, -79.790, -79.780)  # joined to 10
    segment(12, -79.780, -79.770, kind="Virtual Flow")  # a lake: the walk stops
    segment(13, -79.770, -79.760)  # beyond the lake
    segment(14, -79.900, -79.890, lat=43.601)  # a separate brook beside it
    gbif(db, "creekchub", "2020-05-01", 43.6001, -79.7855, protocol="seine", event="a")
    gbif(db, "darter", "2020-05-01", 43.6001, -79.7650, protocol="seine", event="b")
    gbif(db, "sucker", "2020-05-01", 43.6011, -79.8950, protocol="seine", event="c")
    water = assemblage.classify_water(db, 43.6001, -79.795)
    assert (water.basis, water.water_class, water.ogf_id) == ("stream_segment", "creek", 10)
    assert water.name == "Unnamed Brook"
    assert listed(build_species_at(db, 43.6001, -79.795)) == {"Creek Chub"}


def test_a_stream_with_no_name_is_an_unsized_stream_that_fits_creek_fish(db):
    db["stream_segments"].insert(
        {
            "ogf_id": 20,
            "watercourse_type": "Stream",
            "length_m": 800,
            "geom_wkt": "LINESTRING(-79.80 43.62, -79.79 43.62)",
            "start_node": "a",
            "end_node": "b",
            "jurisdiction": "CA-ON",
            "min_lon": -79.80,
            "max_lon": -79.79,
            "min_lat": 43.62,
            "max_lat": 43.62,
            "centroid_lat": 43.62,
            "centroid_lng": -79.795,
        }
    )
    gbif(db, "chub", "2020-05-01", 43.6201, -79.795, protocol="seine", event="z")
    resp = build_species_at(db, 43.6201, -79.795)
    assert resp.place.water_class == "stream" and resp.place.label == "Stream"
    assert listed(resp) == {"Hornyhead Chub"}


def test_first_nations_water_is_never_predicted(db, tmp_path, monkeypatch):
    from src.models.exclusion_zone import ExclusionZone
    from src.services import quiet_water

    zone = ExclusionZone(
        id="test_zone", name="Test zone", bbox=(-79.9, 43.5, -79.7, 43.6), note="x"
    )
    monkeypatch.setattr(quiet_water, "load_exclusions", lambda _j: [zone])
    gbif(db, "sucker", "2020-05-01", 43.5503, -79.78, protocol="seine", event="e1")
    resp = build_species_at(db, *RIVER_TAP)
    assert resp.empty_key == "first_nations_water" and listed(resp) == set()
    assert resp.empty_text == render.SPECIES_AT_FIRST_NATIONS


def test_stocking_note_shows_only_while_stocking_records_are_not_loaded(db):
    gbif(db, "sucker", "2020-05-01", *NEAR, protocol="seine", event="e1")
    assert render.SPECIES_AT_NO_STOCKING in build_species_at(db, *MOUTH_TAP).notes
    db["stocking_records"].insert(
        {"record_id": "s1", "waterbody_name": "x", "species": "x", "year": 2024}
    )
    assert render.SPECIES_AT_NO_STOCKING not in build_species_at(db, *MOUTH_TAP).notes


# ── the personal layer ───────────────────────────────────────────────────────


def _record_three_surveys(db):
    for key in ("sucker", "pike", "creekchub"):
        gbif(db, key, "2020-05-01", *NEAR, protocol="seine", event=f"ev-{key}")


def test_the_groups_do_not_change_for_the_angler_only_the_order_and_marks(db):
    _record_three_surveys(db)
    for common in ELSEWHERE:  # ten confirmed species, none recorded here
        catch(db, 2, common)
    profile_store.set_declared(db, 2, "signal:explore", 0.9, 3.0, is_override=True)
    catch(db, 2, "white sucker")
    shared = build_species_at(db, *MOUTH_TAP)
    mine = build_species_at(db, *MOUTH_TAP, user_id=2)
    assert listed(shared) == listed(mine) == {"White Sucker", "Northern Pike", "Creek Chub"}
    assert [len(g.species) for g in shared.groups] == [len(g.species) for g in mine.groups]
    assert not shared.personalised and mine.personalised
    here = mine.groups[0].species
    assert here[-1].name == "White Sucker"  # caught already: it sinks below the two gaps
    assert [f.highlight for f in here] == [species_interest.REASON_DEX_GAP] * 2 + [None]


def test_a_new_angler_with_few_catches_gets_the_shared_order_and_no_marks(db):
    _record_three_surveys(db)
    catch(db, 2, "walleye")
    mine = build_species_at(db, *MOUTH_TAP, user_id=2)
    assert not mine.personalised
    assert all(f.highlight is None for g in mine.groups for f in g.species)
    assert names(mine.groups[0]) == names(build_species_at(db, *MOUTH_TAP).groups[0])


def test_the_explore_dial_sets_how_far_a_gap_lifts_a_fish():
    fish = species_interest.Candidate("Esox lucius", "Northern Pike")

    def lift(dial):
        angler = species_interest.AnglerInterest(caught_species=10, explore=dial)
        return species_interest.interest_in(fish, angler).score

    assert lift(1.0) > lift(0.5) > lift(0.0) > 0


def test_micro_focus_moves_small_fish_up_and_stable_order_holds_otherwise():
    micro = species_interest.AnglerInterest(micro_focus=0.8)
    darter = species_interest.Candidate("Etheostoma caeruleum", "Rainbow Darter")
    pike = species_interest.Candidate("Esox lucius", "Northern Pike")
    ranked = species_interest.rank_for_angler([pike, darter], micro, lambda c: c)
    assert [(c.common, why) for c, why in ranked] == [
        ("Rainbow Darter", species_interest.REASON_MICRO),
        ("Northern Pike", None),
    ]
    nobody = species_interest.rank_for_angler([pike, darter], None, lambda c: c)
    assert [c.common for c, _ in nobody] == ["Northern Pike", "Rainbow Darter"]
    assert species_interest.AnglerInterest().goals == {}  # the seam for the questionnaire


def test_a_signal_added_to_the_seam_is_used_without_other_changes(monkeypatch):
    def prefers_pike(fish, angler):
        return (
            species_interest.Interest(5.0, "Your goal") if fish.common == "Northern Pike" else None
        )

    monkeypatch.setattr(species_interest, "SIGNALS", (*species_interest.SIGNALS, prefers_pike))
    darter = species_interest.Candidate("Etheostoma caeruleum", "Rainbow Darter")
    pike = species_interest.Candidate("Esox lucius", "Northern Pike")
    ranked = species_interest.rank_for_angler(
        [darter, pike], species_interest.AnglerInterest(), lambda c: c
    )
    assert [(c.common, why) for c, why in ranked] == [
        ("Northern Pike", "Your goal"),
        ("Rainbow Darter", None),
    ]


# ── the route and the flag ───────────────────────────────────────────────────


@pytest.fixture
def client(db, tmp_path, monkeypatch):
    import src.storage.database as database
    from src.api.main import app

    path = tmp_path / "api.db"
    shutil.copy(db.conn.execute("PRAGMA database_list").fetchone()[2], path)
    monkeypatch.setattr(database, "DB_PATH", path)
    monkeypatch.setenv("FISHBOT_API_KEY", "right-key")
    monkeypatch.delenv("FISHBOT_PUBLIC_DEMO", raising=False)
    return TestClient(app)


def test_the_route_is_off_unless_the_flag_is_set(client, monkeypatch):
    monkeypatch.delenv("FISHDEX_SPECIES_AT", raising=False)
    assert client.get("/map/species-at", params={"lat": LAT, "lng": -79.58}).status_code == 404
    assert client.get("/map/spots/labels").json()["features"] == {"species_at": False}


def test_the_route_answers_when_the_flag_is_set(client, db, monkeypatch):
    monkeypatch.setenv("FISHDEX_SPECIES_AT", "1")
    resp = client.get("/map/species-at", params={"lat": MOUTH_TAP[0], "lng": MOUTH_TAP[1]})
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, no-store"
    body = resp.json()
    assert [g["key"] for g in body["groups"]] == ["here", "possibly_here"]
    assert client.get("/map/spots/labels").json()["features"] == {"species_at": True}
    assert client.get("/map/species-at", params={"lat": 91, "lng": 0}).status_code == 422
    assert client.get("/map/species-at").status_code == 422


def test_two_scientific_names_for_one_fish_are_listed_once_through_the_route(
    client, db, monkeypatch
):
    """A synonym (iNaturalist) and the file's name (GBIF) for one fish must be one entry.

    Before the merge this raised in the response model and the route answered 500.
    """
    monkeypatch.setenv("FISHDEX_SPECIES_AT", "1")
    inat(db, "pike", "2025-05-01", *NEAR)
    sci, common = FISH["pike"]
    upsert_gbif_observations(
        db,
        [
            GBIFObservation(
                gbif_key=next(_ids),
                species="Esox americanus lucius",  # a synonym: another binomial, same common name
                common_name=common,
                taxon_key=1,
                lat=NEAR[0],
                lng=NEAR[1],
                observed_on=date(2024, 6, 1),
                dataset_name="ROM",
                basis_of_record="HUMAN_OBSERVATION",
                coordinate_uncertainty_m=10,
                jurisdiction="CA-ON",
            )
        ],
    )
    import src.storage.database as database

    shutil.copy(db.conn.execute("PRAGMA database_list").fetchone()[2], database.DB_PATH)

    resp = client.get("/map/species-at", params={"lat": MOUTH_TAP[0], "lng": MOUTH_TAP[1]})

    assert resp.status_code == 200
    shown = [s["name"] for g in resp.json()["groups"] for s in g["species"]]
    assert shown.count("Northern Pike") == 1
