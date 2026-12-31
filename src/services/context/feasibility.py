"""Whether a place is something this angler can actually do: the capability rules.

Precedence, as the goals-model report fixes it: *rules and capabilities come first*, then
what the person asks for, then declared and blended style. Nothing in this module reads a
style, a goal or a fit score, and callers apply it after ranking, so a preference can
reorder what is feasible but can never bring back something that is not.

Three checks, each returning data and never wording (the words live in
`capability_words.py` and are rendered only in `render.py`):

  * **access**: does the way they fish match how the place is fished? Evidence comes from
    what the spot record carries (a mapped public fishing spot; a mapped boat launch). The
    data holds no "boat-only" fact, so the one negative verdict is *as mapped*: a launch is
    the only way in the map shows. Everything else is `unknown`, never assumed fine.
  * **travel** and **time**: the one-way travel they said feels right and the total time
    they have, applied to the straight-line distance from their starting area. No route is
    computed, so a bound is only *enforced* where the place is out of reach even at the
    fastest plausible speed for their transport; otherwise the answer is `unverified`
    ("not shown to be in reach"), never "fine".

An unknown, unanswered or "varies" capability checks nothing and says so.
"""

import math

from src.models.capabilities import (
    AccessCheck,
    AccessMode,
    CapabilityProfile,
    ReachCheck,
    SpotFeasibility,
)
from src.models.spot import Spot

# The fastest plausible straight-line speed for each way of travelling, in km/h. They are
# deliberately generous (a car at motorway speed in a straight line) so that "beyond"
# only ever means impossible, never merely slow. "Mixed" and an unstated mode take the
# fastest, for the same reason: an exclusion has to be safe.
OPTIMISTIC_KMH = {"walk": 6.0, "cycle": 25.0, "transit": 60.0, "car": 100.0, "mixed": 100.0}
UNSTATED_TRANSPORT_KMH = 100.0

# The least time on the water that makes an outing an outing. An hour of total time with
# a half-hour each way leaves none.
MIN_ON_WATER_MINUTES = 30

# A boat launch with no parking, trailhead or road crossing mapped nearby: the only way
# in the map shows is by water.
VESSEL_MODES: tuple[AccessMode, ...] = ("paddlecraft", "boat")

_EARTH_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line km between two points."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 2 * _EARTH_KM * math.asin(math.sqrt(a))


def haversine_km_many(lat1: float, lng1: float, lats, lngs):
    """The same distance from one point to a whole pandas column, in one pass.

    numpy is imported here, not at module level: the context layer is imported by code
    that never ranks anything (renderers, the API's cold start), and pandas/numpy are
    only needed once `explore()` has a table to rank.
    """
    import numpy as np

    p1, p2 = np.radians(lat1), np.radians(lats)
    a = (
        np.sin((p2 - p1) / 2) ** 2
        + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lngs - lng1) / 2) ** 2
    )
    return 2 * _EARTH_KM * np.arcsin(np.sqrt(a))


def optimistic_kmh(cap: CapabilityProfile) -> float:
    mode = cap.transport.mode if cap.transport.state == "known" else None
    return OPTIMISTIC_KMH.get(mode or "", UNSTATED_TRANSPORT_KMH)


# ── access ────────────────────────────────────────────────────────────────────


def spot_access_needs(spot: Spot) -> tuple[list[AccessMode], str | None]:
    """The ways a spot can be fished from, as far as its record says, and the basis.

    `([], None)` means the record says nothing either way. A boat launch mapped near a
    spot makes it fishable by water; it does not say the bank is closed, so a launch
    alone is not a vessel-only claim unless nothing else reaches it.
    """
    if spot.kind == "public_fishing":
        return ["shore"], "mapped_fishing_spot"
    kinds = {r.kind for r in spot.getting_there}
    on_foot = bool(kinds & {"parking", "trail_head"}) or bool(spot.bridges)
    if "boat_launch" in kinds and not on_foot and spot.getting_there_status == "found":
        return list(VESSEL_MODES), "mapped_launch_only"
    if "boat_launch" in kinds:
        return [], "launch_mapped"
    return [], None


def check_access(cap: CapabilityProfile, spot: Spot) -> AccessCheck:
    needs, basis = spot_access_needs(spot)
    water = cap.water_access
    if water.state != "known":
        return AccessCheck(verdict="unknown", basis="angler_unknown", needs=needs)
    if not needs:
        return AccessCheck(verdict="unknown", basis=basis or "access_not_mapped", needs=[])
    if set(water.routine) & set(needs):
        return AccessCheck(verdict="fits", basis=basis, needs=needs)
    if set(water.occasional) & set(needs):
        return AccessCheck(verdict="occasional", basis=basis, needs=needs)
    if basis == "mapped_launch_only":
        return AccessCheck(verdict="not_available", basis=basis, needs=needs)
    # A mapped fishing spot suits a bank angler; that a boater could also go says nothing
    # about this angler's way in, so it is left unknown rather than ruled out.
    return AccessCheck(verdict="unknown", basis=basis, needs=needs)


# ── reach ─────────────────────────────────────────────────────────────────────


def check_travel(cap: CapabilityProfile, km: float | None) -> ReachCheck:
    t = cap.travel_limit
    if t.state == "unbounded":
        return ReachCheck(verdict="unbounded", km=_round(km), basis="no_limit")
    if t.state != "known" or t.one_way_minutes is None:
        return ReachCheck(verdict="unknown", km=_round(km), basis="limit_not_known")
    if km is None:
        return ReachCheck(
            verdict="unknown", bound_minutes=t.one_way_minutes, basis="no_starting_area"
        )
    least = minutes_for(km, optimistic_kmh(cap))
    verdict = "beyond" if least > t.one_way_minutes else "unverified"
    return ReachCheck(
        verdict=verdict,
        km=_round(km),
        bound_minutes=t.one_way_minutes,
        minimum_minutes=least,
        basis="straight_line",
    )


def check_time(cap: CapabilityProfile, km: float | None) -> ReachCheck:
    o = cap.outing_time
    if o.state == "unbounded":
        return ReachCheck(verdict="unbounded", km=_round(km), basis="no_limit")
    if o.state == "varies":
        return ReachCheck(verdict="unknown", km=_round(km), basis="varies")
    if o.state != "known" or o.total_minutes is None:
        return ReachCheck(verdict="unknown", km=_round(km), basis="limit_not_known")
    if km is None:
        return ReachCheck(
            verdict="unknown", bound_minutes=o.total_minutes, basis="no_starting_area"
        )
    least = 2 * minutes_for(km, optimistic_kmh(cap)) + MIN_ON_WATER_MINUTES
    verdict = "beyond" if least > o.total_minutes else "unverified"
    return ReachCheck(
        verdict=verdict,
        km=_round(km),
        bound_minutes=o.total_minutes,
        minimum_minutes=least,
        basis="straight_line",
    )


def minutes_for(km: float, kmh: float) -> int:
    """Whole minutes, rounded down: the least a trip could take, never more."""
    return int(km / kmh * 60.0)


def distance_from_home(cap: CapabilityProfile, lat: float, lng: float) -> float | None:
    h = cap.home
    if h.state != "known" or h.lat is None or h.lng is None:
        return None
    return haversine_km(h.lat, h.lng, lat, lng)


def _round(km: float | None) -> float | None:
    return None if km is None else round(km, 1)


def beyond_reach(cap: CapabilityProfile, km: float) -> bool:
    """Whether a place `km` from the starting area is out of reach on a known bound.

    The same rule `check_travel`/`check_time` apply, in one boolean, for a caller that
    screens many places at once (`explore()` over a whole parquet).
    """
    return check_travel(cap, km).verdict == "beyond" or check_time(cap, km).verdict == "beyond"


# ── one place ─────────────────────────────────────────────────────────────────


def assess_spot(cap: CapabilityProfile, spot: Spot) -> SpotFeasibility:
    km = distance_from_home(cap, spot.lat, spot.lng)
    return SpotFeasibility(
        access=check_access(cap, spot), travel=check_travel(cap, km), time=check_time(cap, km)
    )


def assess_point(cap: CapabilityProfile, lat: float, lng: float) -> SpotFeasibility:
    """A place that is only a point (a stream reach from `explore()`): how it is fished
    is not mapped for it, so access is unknown; the reach checks apply as for a spot."""
    km = distance_from_home(cap, lat, lng)
    return SpotFeasibility(
        access=AccessCheck(
            verdict="unknown",
            basis="angler_unknown" if cap.water_access.state != "known" else "access_not_mapped",
        ),
        travel=check_travel(cap, km),
        time=check_time(cap, km),
    )
