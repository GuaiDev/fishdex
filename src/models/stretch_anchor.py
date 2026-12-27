"""Pydantic models for Level 2 of the explore map: anchors inside a stretch.

An anchor is a feature worth tapping once the map has zoomed into a stretch:
a confluence, a dam and the tailwater below it, the lake mouth, a place to
park or cross the water. Each belongs to one stretch and says where it came
from — the OHN network's topology, OpenStreetMap, or the curation file (a
curated mouth) — so a later step that explains an anchor can tell a surveyed
fact from a derived one.

Anchors are located features, not fish predictions. Nothing here says a
confluence holds fish; it says two channels meet there.
"""

from typing import Literal

from pydantic import BaseModel, Field

from src.models.jurisdiction import JurisdictionCode
from src.models.stretch import StretchId

AnchorType = Literal["confluence", "dam", "tailwater", "lake_mouth", "access_point"]

# What kind of dam-like structure, or what kind of access, an anchor is.
# confluence, tailwater and lake_mouth carry no subtype.
DamKind = Literal["dam", "weir", "lock"]
AccessKind = Literal["parking", "trail_head", "boat_launch", "fishing_spot", "road_crossing"]

AnchorSource = Literal["ohn_topology", "osm", "curated", "ohn_outline"]


class StretchAnchor(BaseModel):
    """A located feature inside a stretch, as stored in stretch_anchors."""

    # Stable across rebuilds: built from the stretch id and a key that comes
    # from the feature itself (OHN node coordinates, OSM element id), never
    # from list position — a saved pin must still point at the same place
    # after the stretches are rebuilt.
    anchor_id: str = Field(pattern=r"^[a-z0-9][a-z0-9:_.-]*$")
    stretch_id: StretchId
    jurisdiction: JurisdictionCode
    anchor_type: AnchorType
    subtype: str | None = None
    name: str | None = None  # only where a source gives one; never invented
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    source: AnchorSource
    source_ref: str  # "ogf:123,456" (OHN segments) or "way/123" (OSM element)
    # Nearest segment of the stretch and how far the feature sits from it.
    ogf_id: int | None = None
    snap_distance_m: float | None = Field(default=None, ge=0)
    # Type-specific facts: a confluence's tributary and its size, a dam's
    # tailwater reach, an access point's OSM tags worth keeping. JSON-safe.
    attributes: dict = Field(default_factory=dict)
    built_at: str


class StretchSegmentLine(BaseModel):
    """One OHN segment of a stretch, drawn at full detail for the zoomed view.

    The stretch's own geometry is simplified for province zoom; these are what
    the map draws once the stretch fills the screen.
    """

    ogf_id: int
    stretch_id: StretchId
    jurisdiction: JurisdictionCode
    name: str | None = None
    geometry: dict  # GeoJSON LineString, or MultiLineString where a lake outline cut it


# ── build diagnostics ─────────────────────────────────────────────────────────

AnchorIssueKind = Literal[
    "osm_unavailable",  # Overpass failed for a stretch; OSM anchors carried over or absent
    "osm_not_cached",  # cache-only run, nothing cached; Overpass was not asked
    "osm_skipped",  # not tried: Overpass had failed for several stretches in a row
    "osm_empty_unconfirmed",  # Overpass answered with nothing and a second ask did not confirm it
    "tailwater_unverified",  # a dam sits on water whose flow direction OHN has not verified
]


OsmCoverageStatus = Literal["fetched", "not_fetched", "empty_unconfirmed"]

# Written to `StretchOsmCoverage.detail` when a stretch's corridor came back empty on two
# asks. The listed-stretch gate reads it to tell a verified "nothing there" from a
# `fetched` row that carries no anchors and no proof.
CONFIRMED_EMPTY_DETAIL = "confirmed empty: two Overpass answers agreed"


class StretchOsmCoverage(BaseModel):
    """Whether OpenStreetMap was ever fetched for a stretch.

    This is what lets "no parking found" (OSM was read and held none) be told
    apart from "no parking looked up" (OSM was never read for this water, or the
    only attempts failed). A stretch whose latest fetch failed but which still
    carries an earlier build's OSM anchors stays `fetched`. `empty_unconfirmed` is
    a third fact: Overpass answered with nothing and a second ask could not confirm
    it, so no card may say "none found" for this water.
    """

    stretch_id: StretchId
    status: OsmCoverageStatus
    detail: str = ""
    checked_at: str


_OSM_ISSUE_KINDS = ("osm_unavailable", "osm_not_cached", "osm_skipped", "osm_empty_unconfirmed")


class AnchorBuildIssue(BaseModel):
    stretch_id: StretchId
    kind: AnchorIssueKind
    detail: str


class AnchorBuildReport(BaseModel):
    jurisdiction: JurisdictionCode
    stretches: int
    anchors_total: int = 0
    by_stretch: dict[StretchId, dict[str, int]] = Field(default_factory=dict)
    by_type: dict[str, int] = Field(default_factory=dict)
    # Candidates seen and deliberately not published, by reason. A count that
    # separates "nothing there" from "found and filtered" belongs in the return
    # value, not in a log nobody reads.
    dropped: dict[str, int] = Field(default_factory=dict)
    issues: list[AnchorBuildIssue] = Field(default_factory=list)
    carried_over_stretches: list[StretchId] = Field(default_factory=list)
    # Stretches with no OSM data at all after this build: never fetched, or every
    # attempt failed and there was nothing from an earlier build to keep. Their
    # spots say "not fetched" for getting there, not "nothing found".
    osm_not_fetched: list[StretchId] = Field(default_factory=list)
    osm_fetched: int = 0
    # Stretches whose corridor Overpass answered with nothing on two asks (a verified
    # "none found"), and those whose empty answer a second ask could not confirm.
    osm_confirmed_empty: list[StretchId] = Field(default_factory=list)
    osm_empty_unconfirmed: list[StretchId] = Field(default_factory=list)

    def drop(self, reason: str, n: int = 1) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + n

    @property
    def stretches_without_osm(self) -> list[StretchId]:
        return sorted({i.stretch_id for i in self.issues if i.kind in _OSM_ISSUE_KINDS})

    @property
    def osm_skipped(self) -> list[StretchId]:
        """Stretches never tried because the build gave up on a failing Overpass."""
        return sorted({i.stretch_id for i in self.issues if i.kind == "osm_skipped"})
