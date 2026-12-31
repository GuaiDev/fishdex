"""What an angler can actually do: the typed capability profile and the rules it feeds.

The questionnaire stores how someone fishes, travels, how far and how long they will go.
These tests pin what changes because of it: the profile is read from the *newest* answers,
unknown is carried as unknown, a limit is enforced only where it is certain, and a
preference never brings back what a limit removed. All databases are throwaway copies.
"""

import json
from pathlib import Path

import pytest

from src.models.capabilities import CapabilityProfile
from src.models.spot import AccessRef
from src.services.context import capabilities
from src.services.context.capability_reader import MAPPED_OPTIONS
from src.services.context.feasibility import (
    assess_point,
    assess_spot,
    check_access,
    check_time,
    check_travel,
    spot_access_needs,
)
from src.services.questionnaire import apply_answers, load_canned_answers, load_question_set
from src.storage import questionnaire as answer_store
from tests.test_spot_card import spot

QS = load_question_set()
OAKVILLE = (43.45, -79.68)


@pytest.fixture
def db(db_factory, tmp_path):
    return db_factory(tmp_path / "capabilities.db")


def make_user(db, user_id=1):
    db["users"].insert(
        {
            "id": user_id,
            "username": f"u{user_id}",
            "display_name": f"U{user_id}",
            "role": "beta",
            "daily_message_limit": 50,
        },
        pk="id",
        replace=True,
    )
    return user_id


def answer(db, user_id=1, base="regular", **over):
    """Save answers the way signup and settings do (the canned set, with some changed)."""
    answers = {**load_canned_answers()[base], **over}
    return apply_answers(db, user_id, QS, QS.validate_answers(answers))


def caps(**fields) -> CapabilityProfile:
    """A capability profile built directly, for the pure rules."""
    base = {
        "answer_version": "goals-style-1",
        "home": {"state": "known", "name": "Oakville", "lat": OAKVILLE[0], "lng": OAKVILLE[1]},
    }
    return CapabilityProfile.model_validate({**base, **fields})


def launch(distance_m=200):
    return AccessRef(
        kind="boat_launch",
        lat=43.5,
        lng=-79.6,
        distance_m=distance_m,
        source_ref="node/1",
    )


def parking():
    return AccessRef(kind="parking", lat=43.5, lng=-79.6, distance_m=150, source_ref="node/2")


def launch_only_spot(**kw):
    return spot(getting_there=[launch()], **kw).model_copy(update={"getting_there_status": "found"})


def km_east(km):
    """A longitude `km` east of Oakville along the same latitude."""
    import math

    return OAKVILLE[1] + km / (111.32 * math.cos(math.radians(OAKVILLE[0])))


# ── the profile is read from the newest answers ──────────────────────────────


def test_the_profile_is_typed_from_the_answers(db):
    make_user(db)
    answer(
        db,
        water_access=["shore", "wading", "borrowed"],
        transport="cycle",
        travel_limit="m15",
        outing_time="h1",
    )
    cap = capabilities(db, user_id=1)
    assert cap.answered and cap.answer_version == "goals-style-1"
    assert cap.water_access.state == "known"
    assert cap.water_access.routine == ["shore", "wading"]
    assert cap.water_access.occasional == ["boat"]  # borrowed is a boat, only now and then
    assert cap.transport.mode == "cycle"
    assert (cap.travel_limit.state, cap.travel_limit.one_way_minutes) == ("known", 15)
    assert (cap.outing_time.state, cap.outing_time.total_minutes) == ("known", 60)
    assert cap.home.state == "known" and cap.home.name == "Oakville, ON"


def test_an_edit_in_settings_applies_at_once_and_the_old_answers_are_kept(db):
    make_user(db)
    answer(db, water_access=["shore"], travel_limit="m15")
    assert capabilities(db, user_id=1).travel_limit.one_way_minutes == 15
    answer(db, water_access=["boat"], travel_limit="m120")
    cap = capabilities(db, user_id=1)
    assert cap.answer_version == "goals-style-1.r2"
    assert cap.water_access.routine == ["boat"]
    assert cap.travel_limit.one_way_minutes == 120
    # What the person first said is still on record next to what they say now.
    assert answer_store.get_answers(db, 1, "goals-style-1")["water_access"] == ["shore"]


def test_not_sure_is_unknown_and_never_a_default(db):
    make_user(db)
    answer(db, base="pond")  # every capability answered "Not sure yet"
    cap = capabilities(db, user_id=1)
    assert cap.answered
    assert cap.water_access.state == "unknown" and cap.water_access.routine == []
    assert cap.transport.state == "unknown" and cap.transport.mode is None
    assert cap.travel_limit.state == "unknown" and cap.travel_limit.one_way_minutes is None
    assert cap.outing_time.state == "unknown" and cap.outing_time.total_minutes is None
    assert not cap.anything_known


def test_no_limit_and_it_varies_are_answers_that_are_not_unknown(db):
    make_user(db)
    answer(db, travel_limit="flexible", outing_time="varies")
    cap = capabilities(db, user_id=1)
    assert cap.travel_limit.state == "unbounded" and cap.travel_limit.one_way_minutes is None
    assert cap.outing_time.state == "varies" and cap.outing_time.total_minutes is None
    answer(db, outing_time="full_day")
    assert capabilities(db, user_id=1).outing_time.state == "unbounded"


def test_an_account_that_never_answered_is_not_asked_anything_is_assumed(db):
    make_user(db)
    cap = capabilities(db, user_id=1)
    assert not cap.answered and cap.answer_version is None
    for field in (cap.water_access, cap.transport, cap.travel_limit, cap.outing_time):
        assert field.state == "not_asked"
    assert cap.home.state == "unknown"


def test_one_person_never_reads_anothers_capabilities(db):
    make_user(db, 1)
    make_user(db, 2)
    answer(db, 1, water_access=["boat"])
    answer(db, 2, water_access=["shore"])
    assert capabilities(db, user_id=1).water_access.routine == ["boat"]
    assert capabilities(db, user_id=2).water_access.routine == ["shore"]


def test_a_stored_answer_that_no_longer_fits_the_questions_is_not_asked_not_guessed(db):
    make_user(db)
    answer(db)
    # A reworded option, as a later question set might leave behind.
    db.execute(
        "UPDATE questionnaire_answers SET value = ? WHERE user_id = 1 AND key = 'travel_limit'",
        [json.dumps("m999")],
    )
    db.conn.commit()
    cap = capabilities(db, user_id=1)
    assert cap.travel_limit.state == "not_asked"
    assert cap.transport.state == "known"  # the rest is unaffected


def test_every_option_the_questions_offer_means_something_to_the_reader():
    """Adding an option without saying what it means must fail here, not become 'unknown'."""
    data = json.loads(Path("data/questionnaire/questions.json").read_text())
    for q in data["questions"]:
        if q["id"] not in MAPPED_OPTIONS:
            continue
        offered = {o["value"] for o in q["options"] if not o.get("unknown")}
        assert offered == set(MAPPED_OPTIONS[q["id"]]), q["id"]


def test_one_formula_measures_a_single_place_and_a_whole_ranking():
    import pandas as pd

    from src.services.context.feasibility import haversine_km, haversine_km_many

    lats = pd.Series([43.5, 44.0, 45.0])
    lngs = pd.Series([-79.0, -80.0, -75.0])
    many = haversine_km_many(OAKVILLE[0], OAKVILLE[1], lats, lngs)
    for lat, lng, got in zip(lats, lngs, many, strict=True):
        assert got == pytest.approx(haversine_km(OAKVILLE[0], OAKVILLE[1], lat, lng))
    assert haversine_km(*OAKVILLE, *OAKVILLE) == 0


# ── access: how they fish against how the place is fished ────────────────────


def test_a_shore_angler_is_not_sent_to_water_whose_only_mapped_way_in_is_a_launch():
    cap = caps(water_access={"state": "known", "routine": ["shore", "wading"]})
    f = assess_spot(cap, launch_only_spot())
    assert f.access.verdict == "not_available" and f.access.basis == "mapped_launch_only"
    assert f.excluded


def test_a_boat_or_paddlecraft_angler_fits_launch_only_water():
    for mode in ("boat", "paddlecraft"):
        cap = caps(water_access={"state": "known", "routine": [mode]})
        assert check_access(cap, launch_only_spot()).verdict == "fits"


def test_a_borrowed_boat_is_an_occasional_fit_never_an_everyday_one():
    cap = caps(water_access={"state": "known", "routine": ["shore"], "occasional": ["boat"]})
    f = assess_spot(cap, launch_only_spot())
    assert f.access.verdict == "occasional" and not f.excluded


def test_a_launch_with_a_way_in_on_foot_is_not_a_vessel_only_claim():
    cap = caps(water_access={"state": "known", "routine": ["shore"]})
    s = spot(getting_there=[launch(), parking()]).model_copy(
        update={"getting_there_status": "found"}
    )
    f = assess_spot(cap, s)
    assert f.access.verdict == "unknown" and f.access.basis == "launch_mapped"
    assert not f.excluded


def test_a_mapped_public_fishing_spot_suits_the_shore_and_says_nothing_to_a_boater():
    s = spot(kind="public_fishing")
    assert spot_access_needs(s) == (["shore"], "mapped_fishing_spot")
    shore = caps(water_access={"state": "known", "routine": ["shore"]})
    assert check_access(shore, s).verdict == "fits"
    boater = caps(water_access={"state": "known", "routine": ["boat"]})
    assert check_access(boater, s).verdict == "unknown"  # not ruled out


def test_water_with_nothing_mapped_about_how_it_is_fished_is_unknown_never_fine():
    cap = caps(water_access={"state": "known", "routine": ["shore"]})
    f = assess_spot(cap, spot())
    assert f.access.verdict == "unknown" and f.access.basis == "access_not_mapped"
    assert not f.excluded


def test_an_angler_who_is_not_sure_how_they_fish_is_shown_unknown_and_nothing_is_removed():
    for state in ("unknown", "not_asked"):
        f = assess_spot(caps(water_access={"state": state}), launch_only_spot())
        assert f.access.verdict == "unknown" and f.access.basis == "angler_unknown"
        assert not f.excluded


# ── travel and time: enforced only where it is certain ───────────────────────


def test_a_walker_with_a_short_limit_loses_water_that_is_too_far_even_in_a_straight_line():
    cap = caps(
        transport={"state": "known", "mode": "walk"},
        travel_limit={"state": "known", "one_way_minutes": 15},
    )
    far = check_travel(cap, 3.0)  # 30 minutes on foot at the fastest
    assert far.verdict == "beyond" and far.minimum_minutes == 30 and far.bound_minutes == 15


def test_a_place_inside_the_limit_is_unverified_not_confirmed():
    """No route is computed, so being near is 'not shown to be out of reach', never 'fits'."""
    cap = caps(
        transport={"state": "known", "mode": "walk"},
        travel_limit={"state": "known", "one_way_minutes": 15},
    )
    near = check_travel(cap, 0.5)
    assert near.verdict == "unverified"
    assert near.km == 0.5


def test_the_limit_follows_how_they_travel():
    base = {"travel_limit": {"state": "known", "one_way_minutes": 30}}
    walker = caps(transport={"state": "known", "mode": "walk"}, **base)
    cyclist = caps(transport={"state": "known", "mode": "cycle"}, **base)
    driver = caps(transport={"state": "known", "mode": "car"}, **base)
    assert check_travel(walker, 10).verdict == "beyond"
    assert check_travel(cyclist, 10).verdict == "unverified"
    assert check_travel(cyclist, 20).verdict == "beyond"
    assert check_travel(driver, 20).verdict == "unverified"
    assert check_travel(driver, 60).verdict == "beyond"


def test_a_mixed_or_unstated_way_of_travelling_is_judged_at_the_fastest_so_an_exclusion_is_safe():
    base = {"travel_limit": {"state": "known", "one_way_minutes": 30}}
    for transport in ({"state": "known", "mode": "mixed"}, {"state": "unknown"}):
        cap = caps(transport=transport, **base)
        assert check_travel(cap, 20).verdict == "unverified"  # a car could do 20 km in 30 min
        assert check_travel(cap, 60).verdict == "beyond"


def test_an_unknown_limit_or_no_starting_area_checks_nothing_and_says_so():
    unsure = caps(travel_limit={"state": "unknown"})
    assert check_travel(unsure, 500).verdict == "unknown"
    no_home = caps(
        travel_limit={"state": "known", "one_way_minutes": 15}, home={"state": "unknown"}
    )
    f = assess_point(no_home, 43.0, -79.0)
    assert f.travel.verdict == "unknown" and f.travel.basis == "no_starting_area"
    assert not f.excluded


def test_no_limit_that_matters_is_not_a_check_that_failed():
    cap = caps(travel_limit={"state": "unbounded"}, outing_time={"state": "unbounded"})
    assert check_travel(cap, 900).verdict == "unbounded"
    assert check_time(cap, 900).verdict == "unbounded"
    assert not assess_point(cap, 50.0, -70.0).excluded


def test_outing_time_counts_the_way_there_and_back_and_a_short_time_on_the_water():
    cap = caps(
        transport={"state": "known", "mode": "car"},
        outing_time={"state": "known", "total_minutes": 60},
    )
    # 30 km at the fastest is 18 minutes each way: 36 there and back, 66 with 30 on the water.
    short = check_time(cap, 30)
    assert short.verdict == "beyond" and short.minimum_minutes == 66
    assert check_time(cap, 10).verdict == "unverified"
    assert check_time(caps(outing_time={"state": "varies"}), 10).verdict == "unknown"


def test_a_place_is_excluded_when_any_one_limit_is_certainly_exceeded():
    cap = caps(
        transport={"state": "known", "mode": "car"},
        travel_limit={"state": "known", "one_way_minutes": 120},  # generous
        outing_time={"state": "known", "total_minutes": 60},  # tight
    )
    f = assess_point(cap, OAKVILLE[0], km_east(40))
    assert f.travel.verdict == "unverified" and f.time.verdict == "beyond" and f.excluded


# ── recommendations: the new_to_me list ──────────────────────────────────────

from src.storage.species_ranges import upsert_species_ranges  # noqa: E402
from tests.test_angler_signals import ALICE, CHUB, build_world, go  # noqa: E402
from tests.test_spot_card import species_row  # noqa: E402


@pytest.fixture
def world_db(db):
    upsert_species_ranges(db, [species_row(CHUB[1], CHUB[0])])
    return db


# build_world places spots 5.5 km apart on a line north from 43.0 at -80.0; the angler
# starts at the first one and the others are 5.5 km further away each.
START = (43.0, -80.0)


def start_at(db, user_id, lat, lng):
    from src.models.profile import Location
    from src.storage.profile import set_user_home

    set_user_home(db, user_id, Location(name="Start", lat=lat, lng=lng), "CA-ON")


def explorer(db, world):
    """An explorer of ponds: the style that would otherwise be shown every unvisited pond."""
    for place in world["pond"][:9]:
        go(db, ALICE, place)


def recommended(db):
    from src.services.spots import spots_geojson

    return spots_geojson(db, max_tier=3, new_to_me=True, user_id=ALICE)


def test_an_angler_who_has_not_answered_is_not_filtered_or_annotated(world_db):
    db = world_db
    explorer(db, build_world(db))
    body = recommended(db)
    assert body["meta"]["count"] == 3
    assert "capabilities" not in body["meta"]
    assert all("fits_you" not in f["properties"] for f in body["features"])


def test_a_spot_beyond_the_travel_they_will_do_is_left_out_whatever_their_style_says(world_db):
    db = world_db
    world = build_world(db)
    explorer(db, world)
    unconstrained = recommended(db)
    assert unconstrained["meta"]["count"] == 3
    make_user(db, ALICE)
    answer(db, ALICE, transport="walk", travel_limit="m15")  # 1.5 km on foot
    # Starting at the first pond, every other spot is at least 5.5 km away.
    start_at(db, ALICE, *START)
    body = recommended(db)
    assert body["features"] == []
    # Every spot in view but the one they start at is outside a 15-minute walk.
    assert body["meta"]["capabilities"]["left_out"] == 26
    assert all(e["reasons"] for e in body["meta"]["capabilities"]["examples"])
    # The explorer pattern would have kept all three; only the limit removed them.
    assert body["meta"]["personalisation"]["active"] is True


def test_spots_inside_the_limit_stay_and_carry_what_is_unknown_about_them(world_db):
    db = world_db
    world = build_world(db)
    explorer(db, world)
    make_user(db, ALICE)
    answer(db, ALICE, transport="car", travel_limit="m120", outing_time="varies")
    start_at(db, ALICE, *START)
    body = recommended(db)
    assert body["meta"]["count"] == 3 and body["meta"]["capabilities"]["left_out"] == 0
    for f in body["features"]:
        fits = f["properties"]["fits_you"]
        assert fits["excluded"] is False
        by_kind = {i["kind"]: i for i in fits["items"]}
        # Never "fine": the distance is not checked against a route, and access is not mapped.
        assert by_kind["travel"]["verdict"] == "unverified"
        assert by_kind["time"]["verdict"] == "unknown"
        assert by_kind["access"]["verdict"] == "unknown"


def test_a_boat_only_spot_is_left_out_for_a_shore_angler_and_kept_for_a_boater(world_db):
    db = world_db
    explorer(db, build_world(db))
    # Make every spot launch-only: the one way in the map shows is by water.
    db.execute(
        "UPDATE spots SET getting_there_json = ?, getting_there_status = 'found'",
        [json.dumps([launch().model_dump()])],
    )
    db.conn.commit()
    make_user(db, ALICE)
    answer(db, ALICE, water_access=["shore", "wading"], travel_limit="flexible")
    shore = recommended(db)
    assert shore["features"] == [] and shore["meta"]["capabilities"]["left_out"] == 27
    reasons = shore["meta"]["capabilities"]["examples"][0]["reasons"]
    assert any("boat launch" in r for r in reasons)
    answer(db, ALICE, water_access=["shore", "paddlecraft"], travel_limit="flexible")
    kayak = recommended(db)
    assert kayak["meta"]["count"] == 3
    items = kayak["features"][0]["properties"]["fits_you"]["items"]
    assert items[0]["kind"] == "access" and items[0]["verdict"] == "fits"


def test_the_plain_map_still_lists_everything_a_limit_only_shapes_what_is_recommended(world_db):
    from src.services.spots import spots_geojson

    db = world_db
    explorer(db, build_world(db))
    make_user(db, ALICE)
    answer(db, ALICE, transport="walk", travel_limit="m15")
    start_at(db, ALICE, *START)
    plain = spots_geojson(db, max_tier=3, user_id=ALICE)
    assert plain["meta"]["count"] == 27  # facts are never filtered from the map


# ── the spot card ────────────────────────────────────────────────────────────


def test_the_card_shows_this_person_how_the_spot_fits_and_nobody_else(world_db):
    from src.services.spot_card import build_spot_card

    db = world_db
    build_world(db, ponds=1, creeks=0, rivers=0)
    from src.storage.spots import list_spots

    s = list_spots(db, max_tier=3)[0].model_copy(
        update={"getting_there": [launch()], "getting_there_status": "found"}
    )
    make_user(db, ALICE)
    answer(db, ALICE, water_access=["shore"], travel_limit="flexible")
    card = build_spot_card(db, s, ALICE)
    assert card.fit_for_you is not None and card.fit_for_you.excluded
    assert card.fit_for_you.items[0].kind == "access"
    assert "boat launch" in card.fit_for_you.items[0].text
    # The shared card carries nothing of it, so it can never be cached for someone else.
    assert build_spot_card(db, s, None).fit_for_you is None
    make_user(db, 2)
    assert build_spot_card(db, s, 2).fit_for_you is None  # never answered: nothing assumed


# ── explore(): reaches beyond the limit are counted, not silently dropped ────


def _explore_frame(km_list):
    import pandas as pd

    n = len(km_list)
    return pd.DataFrame(
        {
            "ogf_id": list(range(1, n + 1)),
            "centroid_lat": [OAKVILLE[0]] * n,
            "centroid_lng": [km_east(k) for k in km_list],
            "stream_order": [3] * n,
            "watercourse_name": [f"Creek {k} km" for k in km_list],
            "watercourse_type": ["Stream"] * n,
            "untapped_score_balanced": [2.0 - 0.01 * i for i in range(n)],
            "observation_pressure": [0.1] * n,
            "access_score": [0.3] * n,
            "is_confluence_segment": [False] * n,
            "do_median_mgl": [float("nan")] * n,
        }
    )


def test_explore_leaves_out_reaches_beyond_the_travel_they_will_do_and_says_so(db, monkeypatch):
    from src.services.context import explore
    from src.services.context.render import render_explore

    make_user(db)
    answer(db, transport="cycle", travel_limit="m30")  # 12.5 km at the fastest
    monkeypatch.setattr(
        "src.services.untapped_potential.load_cached_untapped",
        lambda: _explore_frame([2, 8, 30, 45]),
    )
    resp = explore(db, lat=OAKVILLE[0], lng=km_east(10), radius_km=80, user_id=1)
    assert [r.name for r in resp.results] == ["Creek 2 km", "Creek 8 km"]
    assert resp.excluded_by_capability == 2
    assert len(resp.excluded_by_capability_examples) == 2
    text = render_explore(resp)
    assert "2 candidate(s) left out" in text
    assert "not suggestions for this angler" in text
    # What stays is not claimed to fit: the distance is straight-line and unrouted.
    assert "travel time is not checked" in text


def test_when_every_reach_is_out_of_range_the_answer_says_so_not_that_there_are_no_records(
    db, monkeypatch
):
    from src.services.context import explore
    from src.services.context.render import render_explore

    make_user(db)
    answer(db, transport="walk", travel_limit="m15")
    monkeypatch.setattr(
        "src.services.untapped_potential.load_cached_untapped",
        lambda: _explore_frame([20, 30]),
    )
    resp = explore(db, lat=OAKVILLE[0], lng=km_east(25), radius_km=80, user_id=1)
    assert resp.results == [] and resp.excluded_by_capability == 2
    assert resp.empty_reason is None  # not "no records in the radius"
    text = render_explore(resp)
    assert "no_records_in_radius" not in text
    assert "2 candidate(s) were left out" in text


def test_explore_does_not_filter_anyone_who_has_not_said_how_far(db, monkeypatch):
    from src.services.context import explore

    make_user(db)
    answer(db, base="pond")  # not sure about everything
    monkeypatch.setattr(
        "src.services.untapped_potential.load_cached_untapped",
        lambda: _explore_frame([2, 30, 90]),
    )
    resp = explore(db, lat=OAKVILLE[0], lng=km_east(10), radius_km=150, user_id=1)
    assert len(resp.results) == 3 and resp.excluded_by_capability == 0
    assert all(r.feasibility.travel.verdict == "unknown" for r in resp.results)


def test_explore_for_an_account_that_never_answered_is_unchanged(db, monkeypatch):
    from src.services.context import explore

    make_user(db)
    monkeypatch.setattr(
        "src.services.untapped_potential.load_cached_untapped",
        lambda: _explore_frame([2, 90]),
    )
    resp = explore(db, lat=OAKVILLE[0], lng=km_east(10), radius_km=150, user_id=1)
    assert len(resp.results) == 2 and resp.excluded_by_capability == 0
    assert all(r.feasibility is None for r in resp.results)


# ── the coach and the system prompt ──────────────────────────────────────────

from tests.test_coaching import captured as coach_captured  # noqa: E402,F401  (fixture)


@pytest.fixture
def captured(coach_captured):  # noqa: F811
    return coach_captured


@pytest.fixture
def db_conn(db):
    return db


def test_the_coach_is_told_what_the_angler_can_do_before_how_they_like_to_fish(
    db_conn,
    captured,
):
    from src.services.coaching import get_location_coaching, get_species_coaching

    make_user(db_conn)
    answer(db_conn, water_access=["shore"], transport="walk", travel_limit="m15", outing_time="h1")
    get_species_coaching(db_conn, "creek chub", user_id=1)
    prompt = captured["prompt"]
    assert "What this angler can do" in prompt
    assert "every day: from the shore, the bank or a pier" in prompt
    assert "Travel each way: up to 15 minutes" in prompt
    assert "on foot" in prompt
    # Limits are read before taste, and the rule that style never widens them is stated.
    assert prompt.index("What this angler can do") < prompt.index("Angler style")
    assert "never make something outside these limits acceptable" in prompt
    assert "Never suggest an outing that needs a way of fishing they do not have" in prompt
    db_conn["water_features"].insert(
        {
            "osm_id": "w1",
            "feature_type": "stream",
            "name": "Sixteen Mile Creek",
            "lat": 43.65,
            "lng": -79.38,
        },
        alter=True,
    )
    get_location_coaching(db_conn, "Sixteen Mile Creek", user_id=1)
    assert "Sixteen Mile Creek" in captured["prompt"]
    assert "Never suggest an outing that needs a way of fishing" in captured["prompt"]
    assert captured["prompt"].index("What this angler can do") < captured["prompt"].index(
        "Angler style"
    )


def test_what_the_angler_did_not_say_reaches_the_coach_as_unknown_not_as_fine(
    db_conn,
    captured,
):
    from src.services.coaching import get_species_coaching

    make_user(db_conn)
    answer(db_conn, base="pond")
    get_species_coaching(db_conn, "creek chub", user_id=1)
    prompt = captured["prompt"]
    assert "How they fish: not sure yet" in prompt
    assert "Travel each way: not sure yet" in prompt
    assert "do not assume either" in prompt


def test_an_account_that_never_answered_tells_the_coach_not_to_assume_a_boat_or_a_car(
    db_conn,
    captured,
):
    from src.services.coaching import get_species_coaching

    make_user(db_conn)
    get_species_coaching(db_conn, "creek chub", user_id=1)
    assert "Do not assume a boat, a car or a free day" in captured["prompt"]


def test_a_change_of_answers_reaches_the_next_prompt(db_conn, captured):
    from src.services.coaching import get_species_coaching

    make_user(db_conn)
    answer(db_conn, water_access=["shore"])
    get_species_coaching(db_conn, "creek chub", user_id=1)
    assert "a powered boat" not in captured["prompt"]
    answer(db_conn, water_access=["shore", "boat"])
    get_species_coaching(db_conn, "creek chub", user_id=1)
    assert "a powered boat" in captured["prompt"]


def test_the_chat_system_prompt_carries_the_same_block(db_conn):
    from src.agent.system_prompt import assemble

    make_user(db_conn)
    answer(db_conn, water_access=["paddlecraft"], travel_limit="m60")
    text = assemble("TEMPLATE", db_conn, 1)
    assert "What this angler can do" in text
    assert "a kayak, canoe or other paddlecraft" in text
    assert "up to 1 hour" in text
    assert text.index("What this angler can do") < text.index("Angler style")
