"""Keeping rivers on land: clipping lines and checking points against a lake outline.

The geometry is a small rectangular "lake" at a made-up place, so every distance can be
worked out by hand: one degree of latitude is about 111.3 km.
"""

import pytest

from src.services.lake_clip import (
    LINE_CLIP_DEPTH_M,
    OFFSHORE_TOLERANCE_M,
    LakeShapes,
)

LON = -80.0
SHORE = 43.0  # the lake's north shore
M_PER_DEG_LAT = 111_319.0


def lake(shore=SHORE, south=42.9):
    ring = [[-80.2, south], [-79.8, south], [-79.8, shore], [-80.2, shore], [-80.2, south]]
    return LakeShapes({"Lake Ontario": {"type": "Polygon", "coordinates": [ring]}})


def river(*lats, lon=LON):
    return {"type": "LineString", "coordinates": [[lon, lat] for lat in lats]}


def metres_south(m):
    return SHORE - m / M_PER_DEG_LAT


def test_an_empty_outline_set_is_falsy_and_clips_nothing():
    shapes = LakeShapes({})
    assert not shapes
    line = river(43.1, 43.0)
    assert shapes.clip(line) == (line, 0.0)
    assert shapes.depth_inside_m(LON, 43.0) == 0.0


def test_a_line_that_stays_on_land_is_returned_untouched():
    line = river(43.1, 43.01)
    assert lake().clip(line) == (line, 0.0)


def test_a_line_running_across_the_lake_is_cut_near_the_shore():
    clipped, removed = lake().clip(river(43.1, 42.95))
    lats = [c[1] for c in clipped["coordinates"]]
    # Kept down to LINE_CLIP_DEPTH_M inside the lake, not a metre further.
    assert min(lats) == pytest.approx(metres_south(LINE_CLIP_DEPTH_M), abs=1e-4)
    assert removed == pytest.approx(0.05 * M_PER_DEG_LAT - LINE_CLIP_DEPTH_M, rel=0.02)


def test_a_line_hugging_the_shore_is_not_eaten():
    """Generalised OHN lines stray a few tens of metres into a lake; that is still river."""
    line = river(43.01, metres_south(60))
    assert lake().clip(line) == (line, 0.0)


def test_a_line_entirely_out_in_the_lake_is_removed():
    clipped, removed = lake().clip(river(42.97, 42.95))
    assert clipped is None
    assert removed == pytest.approx(0.02 * M_PER_DEG_LAT, rel=0.02)


def test_line_inside_m_is_what_clip_removes():
    shapes = lake()
    line = river(43.1, 42.97)
    assert shapes.line_inside_m(line) == pytest.approx(shapes.clip(line)[1])


def test_depth_is_zero_on_land_and_grows_offshore():
    shapes = lake()
    assert shapes.depth_inside_m(LON, 43.01) == 0.0
    assert shapes.depth_inside_m(LON, metres_south(1_700)) == pytest.approx(1_700, rel=0.02)
    assert shapes.depth_inside_m(LON, metres_south(300)) < OFFSHORE_TOLERANCE_M


def test_the_crossing_is_where_the_line_enters_the_lake():
    lon, lat = lake().crossing(river(43.1, 42.97))
    assert (lon, lat) == pytest.approx((LON, SHORE), abs=1e-6)


def test_a_line_that_never_reaches_the_lake_has_no_crossing():
    assert lake().crossing(river(43.1, 43.02)) is None


def test_the_crossing_that_ends_the_longest_run_is_the_mouth_not_a_small_bay():
    # A bay: a small notch cut into the north shore, west of the river.
    ring = [
        [-80.2, 42.9],
        [-79.8, 42.9],
        [-79.8, SHORE],
        [-80.05, SHORE],
        [-80.05, SHORE + 0.002],
        [-80.06, SHORE + 0.002],
        [-80.06, SHORE],
        [-80.2, SHORE],
        [-80.2, 42.9],
    ]
    shapes = LakeShapes({"Lake Ontario": {"type": "Polygon", "coordinates": [ring]}})
    # A wandering line dips through the bay, then runs on to the mouth and out across the lake.
    wander = {
        "type": "LineString",
        "coordinates": [
            [-80.055, 43.01],
            [-80.055, 43.001],
            [-80.055, 43.01],
            [LON, 43.01],
            [LON, 42.97],
        ],
    }
    lon, lat = shapes.crossing(wander)
    assert lon == pytest.approx(LON, abs=1e-6)
    assert lat == pytest.approx(SHORE, abs=1e-6)


def test_nearest_shore_names_where_an_offshore_point_belongs():
    lon, lat = lake().nearest_shore(LON, metres_south(1_700))
    assert (lon, lat) == pytest.approx((LON, SHORE), abs=1e-5)
    assert lake().nearest_shore(LON, 43.05) is None


def test_a_multipolygon_outline_is_used_whole():
    ring_a = [[-80.2, 42.9], [-80.1, 42.9], [-80.1, SHORE], [-80.2, SHORE], [-80.2, 42.9]]
    ring_b = [[-79.9, 42.9], [-79.8, 42.9], [-79.8, SHORE], [-79.9, SHORE], [-79.9, 42.9]]
    shapes = LakeShapes(
        {"Two Basins": {"type": "MultiPolygon", "coordinates": [[ring_a], [ring_b]]}}
    )
    assert shapes.depth_inside_m(-80.15, metres_south(1_000)) > 900
    assert shapes.depth_inside_m(-79.85, metres_south(1_000)) > 900
    assert shapes.depth_inside_m(-80.0, metres_south(1_000)) == 0.0
