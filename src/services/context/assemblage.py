"""Which fish can be here: the rules behind the "Here" and "Possibly here" groups.

Given one tapped point, this answers from records and from nothing else:

1. **What water is it?** The point is snapped to the nearest mapped line within
   `SNAP_M` (a curated stretch line or an OHN stream segment) and classed: creek,
   river, river mouth, lake shore or inland lake. A point with no mapped water near
   it has no answer.
2. **Which records are on the same water?** For a stream, the lines joined to the
   tapped one by the hydro network, out to `REACH_KM` of channel (a creek's reach is
   shorter than a river's); for a mouth or a lake, a plain radius. A record counts
   only if it sits within `CORRIDOR_KM` of that reach.
3. **Which records are evidence?** Only precise, dated, post-cutoff ones. A record is
   *locality-level* (a whole arc-minute, two decimals or fewer, an uncertainty over
   1 km, or an iNaturalist geoprivacy-obscured point) and never counts as "recorded
   here"; it is the rule that keeps 1920s museum specimens "from Port Credit" from
   putting sauger, lake trout and cisco on a card. A record older than
   `HISTORICAL_CUTOFF_YEAR` is history, not evidence. iNaturalist counts only at
   research grade.
4. **Grade, with two tiers.** *Here*: a survey catch, or two independent visits (one
   observer, one day, counts once), within `RECENT_YEARS`. *Possibly here*: any other
   precise post-cutoff record on the same water. There is no "not here" tier.
5. **Hidden safety checks.** A fish with no status row, or with any listing signal
   (`status_known_listed`, never `sar_alert`), is never named; with no status file at
   all, no fish are named. A fish that clearly does not fit this class of water
   (`species_traits`) is dropped. Neither check ever *adds* a fish.

No fish is listed from range or habitat alone: every listed fish has a record on this
water, and the record travels with it. This module returns structure only; every
sentence is written in `render.py`.

Today's data cannot do everything the design asks: there are no stocking records, the
species file holds 69 fish, upstream channel length is not stored per segment, and lake
outlines are not held at runtime. PLAN P5.8 records each gap.
"""

import heapq
import logging
import math
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import quote

from sqlite_utils.db import Database

from src.models.context import Provenance, ProvenanceKind
from src.models.species_at import WaterClass
from src.services import species_traits
from src.services.context import place as place_mod
from src.services.context.species import has_status_data, status_known_listed
from src.services.coverage.geometry import lines_of, metres_between, point_to_lines_m
from src.services.water_names import normalize_water_name
from src.storage.species_ranges import query_species_range_exact

logger = logging.getLogger(__name__)

# Records older than this year are history, never evidence. The same cutoff P5.5
# ("Old records") puts on the spot card; one constant so the two never disagree.
HISTORICAL_CUTOFF_YEAR = 1980
# "Recent" for the Here tier.
RECENT_YEARS = 15
# Independent visits (one observer, one day) that make a casual sighting solid.
MIN_VISITS_FOR_HERE = 2

# A point this close to a mapped line is on that water.
SNAP_M = 150.0
# A river line within this of a curated lake mouth is the river's mouth; a point with
# no line but within NEARSHORE_KM of a mouth is the lake shore beside it. 2 km, not the
# 1 km a harbour deserves: the Sixteen Mile line runs 1.6 km out into the lake past the
# real mouth (PLAN P5.3), and the tap at the real mouth must still read as a mouth.
MOUTH_KM = 2.0
NEARSHORE_KM = 1.0
# How far to look for curated mouths. A mouth pin can sit well offshore of its river.
MOUTH_SEARCH_KM = 4.0
# Channel length of connected water that counts as "the same water", by class.
REACH_KM = {"creek": 5.0, "stream": 5.0, "river": 10.0}
# A record this close to the reach's line is on it (lines are thinned to `_STEP_KM`).
CORRIDOR_KM = 0.6
_STEP_KM = 0.25
# Where there is no line to follow: the records within this radius of the tap.
RADIUS_KM = {"river_mouth": 2.0, "great_lake_nearshore": 2.0, "inland_lake": 1.5}
FALLBACK_RADIUS_KM = 2.0
# An uncertainty above this makes a record locality-level.
LOCALITY_UNCERTAINTY_M = 1000.0

_NON_FISHABLE_TYPES = frozenset({"Virtual Flow", "Virtual Connector", "Ditch"})
_FLOW_THROUGH_LAKE = "Virtual Flow"
_KM_PER_DEG = 111.32
_ARC_MINUTE_TOL = 0.005  # arc-minutes: a coordinate rounded to 4 decimals is within 0.003
_CELL = 0.02  # degrees, a little over 2 km: larger than any corridor


# ── what water is this ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Water:
    """The tapped point, classed. `water_class` None means no mapped water is near."""

    water_class: WaterClass | None
    name: str | None = None
    snap_m: float | None = None
    # "stream_segment", "stretch_line", "lake_flow" or "mouth_anchor": what it was matched to.
    basis: str = "none"
    ogf_id: int | None = None
    stretch_river: str | None = None
    lake: str | None = None  # the lake of the curated mouth nearby, when there is one


@dataclass(frozen=True)
class _Line:
    name: str | None
    dist_m: float
    kind: str  # "stream_segment" | "stretch_line"
    ogf_id: int | None
    virtual: bool = False


def classify_water(db: Database, lat: float, lng: float) -> Water:
    """What kind of water is at this point, from the nearest mapped line and curated mouth."""
    line, flow = _nearest_lines(db, lat, lng)
    mouth = _nearest_mouth(db, lat, lng)
    lake = mouth.lake if mouth else None

    if line is not None:
        at_mouth = mouth is not None and mouth.river_km <= MOUTH_KM
        cls: WaterClass = "river_mouth" if at_mouth else _class_for_name(db, line.name)
        return Water(
            cls,
            line.name,
            round(line.dist_m, 1),
            line.kind,
            line.ogf_id,
            line.name if line.kind == "stretch_line" else None,
            lake if at_mouth else None,
        )
    on_shore = mouth is not None and mouth.anchor_km <= NEARSHORE_KM
    if flow is not None or on_shore:
        # Flow lines run through lakes; a curated mouth beside the tap says which lake.
        great = lake is not None and _is_great_lake(lake) and on_shore
        return Water(
            "great_lake_nearshore" if great else "inland_lake",
            lake if on_shore else None,
            round(flow.dist_m, 1) if flow else round(mouth.anchor_km * 1000, 1),
            "lake_flow" if flow else "mouth_anchor",
            flow.ogf_id if flow else None,
            None,
            lake if on_shore else None,
        )
    return Water(None)


def _is_great_lake(name: str) -> bool:
    from src.services.water_bodies import GREAT_LAKES

    return name.strip().lower() in GREAT_LAKES


def _class_for_name(db: Database, name: str | None) -> WaterClass:
    """creek, river or unsized stream: from the water body of that name, else from its words."""
    norm = normalize_water_name(name)
    if norm and "water_bodies" in db.table_names():
        for row in db["water_bodies"].rows_where("type IN ('creek', 'river')", select="name, type"):
            if normalize_water_name(row["name"]) == norm:
                return row["type"]
    words = set((norm or "").split())
    if words & {"creek", "brook", "run"}:
        return "creek"
    if "river" in words:
        return "river"
    return "stream"


def _nearest_lines(db: Database, lat: float, lng: float) -> tuple[_Line | None, _Line | None]:
    """(nearest fishable line within SNAP_M, nearest flow-through-lake line within SNAP_M)."""
    best: _Line | None = None
    flow: _Line | None = None
    for cand in [*_stretch_line_hits(db, lat, lng), *_segment_hits(db, lat, lng)]:
        if cand.dist_m > SNAP_M:
            continue
        if cand.virtual:
            if flow is None or cand.dist_m < flow.dist_m:
                flow = cand
        elif best is None or cand.dist_m < best.dist_m:
            best = cand
    return best, flow


def _stretch_line_hits(db: Database, lat: float, lng: float) -> list[_Line]:
    tables = set(db.table_names())
    if not {"fishing_stretches", "stretch_segment_lines"} <= tables:
        return []
    pad = 0.005
    out: list[_Line] = []
    stretches = db.execute(
        "SELECT stretch_id, river FROM fishing_stretches "
        "WHERE bbox_min_lat <= ? AND bbox_max_lat >= ? AND bbox_min_lng <= ? AND bbox_max_lng >= ?",
        [lat + pad, lat - pad, lng + pad, lng - pad],
    ).fetchall()
    for stretch_id, river in stretches:
        for ogf_id, geom in db.execute(
            "SELECT ogf_id, geometry_geojson FROM stretch_segment_lines WHERE stretch_id = ?",
            [stretch_id],
        ).fetchall():
            dist = point_to_lines_m(lat, lng, lines_of(geom))
            if math.isfinite(dist):
                out.append(_Line(river, dist, "stretch_line", ogf_id))
    return out


def _segment_hits(db: Database, lat: float, lng: float) -> list[_Line]:
    if "stream_segments" not in db.table_names():
        return []
    # Centroids within a few hundred metres cover any segment that passes within SNAP_M.
    ids = place_mod.segments_near(db, lat, lng, radius_km=SNAP_M / 1000 + 0.35)
    out: list[_Line] = []
    for row in _segment_rows(db, ids):
        kind = row["watercourse_type"]
        if kind in _NON_FISHABLE_TYPES and kind != _FLOW_THROUGH_LAKE:
            continue
        line = _wkt_line(row["geom_wkt"])
        if len(line) < 2:
            continue
        dist = point_to_lines_m(lat, lng, [line])
        out.append(
            _Line(
                row["name"] or None,
                dist,
                "stream_segment",
                row["ogf_id"],
                virtual=kind == _FLOW_THROUGH_LAKE,
            )
        )
    return out


def _segment_rows(db: Database, ids: list[int]) -> list[dict]:
    rows: list[dict] = []
    for i in range(0, len(ids), 400):
        chunk = ids[i : i + 400]
        marks = ",".join("?" * len(chunk))
        rows += list(
            db["stream_segments"].rows_where(
                f"ogf_id IN ({marks})",
                chunk,
                select="ogf_id, name, watercourse_type, geom_wkt",
            )
        )
    return rows


def _wkt_line(wkt: str | None) -> list[tuple[float, float]]:
    """(lon, lat) points of a WKT LINESTRING / MULTILINESTRING, flattened; [] if unreadable."""
    if not wkt:
        return []
    try:
        inner = wkt[wkt.index("(") + 1 : wkt.rindex(")")].replace("(", "").replace(")", "")
        pts = [p.split() for p in inner.split(",")]
        return [(float(p[0]), float(p[1])) for p in pts if len(p) >= 2]
    except (ValueError, IndexError):
        return []


@dataclass(frozen=True)
class _Mouth:
    lake: str
    anchor_km: float  # tap to the curated mouth pin, which can sit well offshore
    river_km: float  # tap to the pin or to the river line's own lake end, whichever is nearer


def _nearest_mouth(db: Database, lat: float, lng: float) -> _Mouth | None:
    """The curated lake mouth nearest the tap, if any is within reach.

    A curated mouth pin can sit 1.7 to 2.3 km out in the lake (PLAN P5.3), so a tap on
    the river's last stretch is measured against the river's own lake end as well: the
    stretch's line vertex nearest the pin.
    """
    if "stretch_anchors" not in db.table_names():
        return None
    pad = MOUTH_SEARCH_KM / _KM_PER_DEG
    best: _Mouth | None = None
    for stretch_id, name, alat, alng in db.execute(
        "SELECT stretch_id, name, lat, lng FROM stretch_anchors WHERE anchor_type = 'lake_mouth' "
        "AND lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?",
        [lat - pad, lat + pad, lng - pad * 1.5, lng + pad * 1.5],
    ).fetchall():
        anchor_km = metres_between(lat, lng, alat, alng) / 1000
        end = _lake_end(db, stretch_id, alat, alng)
        end_km = metres_between(lat, lng, end[0], end[1]) / 1000 if end else math.inf
        cand = _Mouth(name or "", anchor_km, min(anchor_km, end_km))
        if min(cand.anchor_km, cand.river_km) <= MOUTH_SEARCH_KM and (
            best is None or cand.river_km < best.river_km
        ):
            best = cand
    return best


def _lake_end(
    db: Database, stretch_id: str, alat: float, alng: float
) -> tuple[float, float] | None:
    """(lat, lng) of the stretch line's vertex nearest the mouth pin."""
    if "stretch_segment_lines" not in db.table_names():
        return None
    best: tuple[float, float] | None = None
    best_m = math.inf
    for (geom,) in db.execute(
        "SELECT geometry_geojson FROM stretch_segment_lines WHERE stretch_id = ?", [stretch_id]
    ).fetchall():
        for line in lines_of(geom):
            for lon, lat in line:
                m = metres_between(alat, alng, lat, lon)
                if m < best_m:
                    best, best_m = (lat, lon), m
    return best


# ── which records are on the same water ───────────────────────────────────────


@dataclass(frozen=True)
class _Rec:
    species: str  # scientific
    common_name: str | None
    lat: float
    lng: float
    year: int | None
    date: str | None
    survey: bool
    precise: bool
    visit: str | None
    source: str
    observer: str | None = None
    observer_url: str | None = None


class _Reach:
    """The water a tap's records must sit on: lines to follow, or a circle around the tap."""

    def __init__(self, lat: float, lng: float, lines: list[list[tuple[float, float]]], radius_km):
        self.lat, self.lng, self.radius_km = lat, lng, radius_km
        self._cells: dict[tuple[int, int], list[tuple[float, float]]] = {}
        for pt in _thin(lines):
            self._cells.setdefault(
                (math.floor(pt[0] / _CELL), math.floor(pt[1] / _CELL)), []
            ).append(pt)
        self.follows_lines = bool(lines)

    def bbox(self) -> tuple[float, float, float, float]:
        """(lat0, lat1, lng0, lng1) holding every place a record could count."""
        if not self.follows_lines:
            d = self.radius_km / _KM_PER_DEG
            return (self.lat - d, self.lat + d, self.lng - d * 1.5, self.lng + d * 1.5)
        pts = [p for cell in self._cells.values() for p in cell]
        pad = CORRIDOR_KM / _KM_PER_DEG * 1.5
        return (
            min(p[0] for p in pts) - pad,
            max(p[0] for p in pts) + pad,
            min(p[1] for p in pts) - pad * 1.5,
            max(p[1] for p in pts) + pad * 1.5,
        )

    def contains(self, lat: float, lng: float) -> bool:
        if not self.follows_lines:
            return metres_between(self.lat, self.lng, lat, lng) / 1000 <= self.radius_km
        ci, cj = math.floor(lat / _CELL), math.floor(lng / _CELL)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for plat, plng in self._cells.get((ci + di, cj + dj), ()):
                    if metres_between(lat, lng, plat, plng) / 1000 <= CORRIDOR_KM:
                        return True
        return False


def _thin(lines: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
    """(lat, lng) points along the lines, no more than `_STEP_KM` apart."""
    return [(lat, lon) for line in lines for lon, lat in _densify(line)]


def _densify(line: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The (lon, lat) points of a line with extra points so none are `_STEP_KM` apart."""
    out: list[tuple[float, float]] = []
    prev = None
    for lon, lat in line:
        if prev is not None:
            gap = metres_between(prev[1], prev[0], lat, lon) / 1000
            steps = int(gap // _STEP_KM) + 1
            for i in range(1, steps):
                f = i / steps
                out.append((prev[0] + (lon - prev[0]) * f, prev[1] + (lat - prev[1]) * f))
        out.append((lon, lat))
        prev = (lon, lat)
    return out


def build_reach(db: Database, lat: float, lng: float, water: Water) -> _Reach:
    """The connected water around the tap, as lines when there is a network to follow."""
    cls = water.water_class
    if cls in RADIUS_KM:
        return _Reach(lat, lng, [], RADIUS_KM[cls])
    cap = REACH_KM.get(cls or "", REACH_KM["stream"])
    lines: list[list[tuple[float, float]]] = []
    if water.basis == "stream_segment" and water.ogf_id is not None:
        lines = _walk_network(db, lat, lng, water.ogf_id, cap)
    elif water.basis == "stretch_line" and water.stretch_river:
        lines = _same_river_lines(db, lat, lng, water.stretch_river, cap)
    return _Reach(lat, lng, lines, FALLBACK_RADIUS_KM)


def _walk_network(
    db: Database, lat: float, lng: float, start_id: int, cap_km: float
) -> list[list[tuple[float, float]]]:
    """Lines of every fishable segment within `cap_km` of channel from the tapped one.

    Joined by shared end nodes, walked both ways. Flow lines through lakes are not
    walked, so a lake cuts the reach instead of carrying records across it.
    """
    if "stream_segments_rtree" not in db.table_names():
        return []
    d = cap_km / _KM_PER_DEG
    rows = db.execute(
        "SELECT s.ogf_id, s.watercourse_type, s.length_m, s.geom_wkt, s.start_node, s.end_node "
        "FROM stream_segments_rtree r JOIN stream_segments s ON s.rowid = r.id "
        "WHERE r.max_lon >= ? AND r.min_lon <= ? AND r.max_lat >= ? AND r.min_lat <= ?",
        [lng - d * 1.5, lng + d * 1.5, lat - d, lat + d],
    ).fetchall()
    segs = {r[0]: r for r in rows if r[1] not in _NON_FISHABLE_TYPES}
    if start_id not in segs:
        return []
    at_node: dict[str, list[int]] = {}
    for ogf_id, _, _, _, a, b in segs.values():
        for node in (a, b):
            if node:
                at_node.setdefault(node, []).append(ogf_id)
    cap_m = cap_km * 1000
    # Channel distance to each node, from the tapped segment (the tap is somewhere on it).
    dist: dict[str, float] = {}
    heap: list[tuple[float, str]] = []
    for node in segs[start_id][4:6]:
        if node:
            dist[node] = 0.0
            heapq.heappush(heap, (0.0, node))
    while heap:
        d, node = heapq.heappop(heap)
        if d > dist.get(node, math.inf):
            continue
        for sid in at_node.get(node, ()):
            _, _, length, _, a, b = segs[sid]
            other = b if node == a else a
            nd = d + (length or 0.0)
            if other and nd <= cap_m and nd < dist.get(other, math.inf):
                dist[other] = nd
                heapq.heappush(heap, (nd, other))
    reached = [
        seg
        for seg in segs.values()
        if seg[0] == start_id
        or min(dist.get(seg[4], math.inf), dist.get(seg[5], math.inf)) <= cap_m
    ]
    return [line for seg in reached if len(line := _wkt_line(seg[3])) >= 2]


def _same_river_lines(
    db: Database, lat: float, lng: float, river: str, cap_km: float
) -> list[list[tuple[float, float]]]:
    """The curated river's lines, cut to the part within `cap_km` (straight-line) of the tap.

    Used where the hydro network is not held locally: the curated stretches of one
    river are one connected water by construction. Straight-line distance is never more
    than channel distance, so this errs towards a longer reach on a winding river. A
    curated line can run for tens of kilometres, so it is cut, not taken whole.
    """
    out: list[list[tuple[float, float]]] = []
    stretch_ids = [
        r[0]
        for r in db.execute("SELECT stretch_id FROM fishing_stretches WHERE river = ?", [river])
    ]
    for stretch_id in stretch_ids:
        for (geom,) in db.execute(
            "SELECT geometry_geojson FROM stretch_segment_lines WHERE stretch_id = ?", [stretch_id]
        ).fetchall():
            for line in lines_of(geom):
                run: list[tuple[float, float]] = []
                for lon, plat in _densify(line):
                    if metres_between(lat, lng, plat, lon) / 1000 <= cap_km:
                        run.append((lon, plat))
                    elif run:
                        out.append(run)
                        run = []
                if run:
                    out.append(run)
    return out


# ── which records are evidence ────────────────────────────────────────────────


def is_locality_level(
    lat: float, lng: float, uncertainty_m: float | None = None, obscured: bool = False
) -> bool:
    """A record that says "somewhere near here", not "at this spot".

    Locality-level: an obscured iNaturalist point; an uncertainty over 1 km; or, with no
    uncertainty stated, both coordinates on a whole arc-minute or both at two decimals or
    fewer (how a museum writes "Port Credit").
    """
    if obscured:
        return True
    if uncertainty_m is not None:
        return uncertainty_m > LOCALITY_UNCERTAINTY_M
    on_minute = all(abs(x * 60 - round(x * 60)) < _ARC_MINUTE_TOL for x in (lat, lng))
    two_decimals = all(abs(x * 100 - round(x * 100)) < 1e-6 for x in (lat, lng))
    return on_minute or two_decimals


def load_records(db: Database, reach: _Reach) -> list[_Rec]:
    """Every fish record on the reach, with the facts the grading rules need."""
    lat0, lat1, lng0, lng1 = reach.bbox()
    box = [lat0, lat1, lng0, lng1]
    tables = set(db.table_names())
    out: list[_Rec] = []
    if "observations" in tables:
        for r in db.execute(
            "SELECT species, common_name, lat, lng, observed_on, observer, observer_id, "
            "COALESCE(is_obscured, 0), COALESCE(source, 'iNaturalist') FROM observations "
            "WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ? AND quality_grade = 'research'",
            box,
        ).fetchall():
            species, common, rlat, rlng, when, observer, observer_id, obscured, source = r
            credit = _inat_credit(observer) if source == "iNaturalist" else {}
            out.append(
                _rec(
                    species,
                    common,
                    rlat,
                    rlng,
                    when,
                    False,
                    is_locality_level(rlat, rlng, None, bool(obscured)),
                    _visit(observer_id or observer, when),
                    source,
                    **credit,
                )
            )
    if "gbif_observations" in tables:
        for r in db.execute(
            "SELECT species, common_name, lat, lng, observed_on, coordinate_uncertainty_m, "
            "sampling_protocol, event_id, recorded_by, dataset_name FROM gbif_observations "
            "WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?",
            box,
        ).fetchall():
            species, common, rlat, rlng, when, unc, protocol, event, by, dataset = r
            survey = bool(protocol or event)
            visit = f"event|{event}" if event else _visit(by or dataset, when)
            source = f"GBIF/{dataset or 'occurrence'}"
            out.append(
                _rec(
                    species,
                    common,
                    rlat,
                    rlng,
                    when,
                    survey,
                    is_locality_level(rlat, rlng, unc),
                    visit,
                    source,
                )
            )
    if "fish_surveys" in tables:
        for r in db.execute(
            "SELECT COALESCE(species_scientific_name, species_common_name), species_common_name, "
            "lat, lng, COALESCE(visit_date, CAST(sample_year AS TEXT)), station_name, "
            "survey_program FROM fish_surveys "
            "WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?",
            box,
        ).fetchall():
            species, common, rlat, rlng, when, station, program = r
            out.append(
                _rec(
                    species,
                    common,
                    rlat,
                    rlng,
                    when,
                    True,
                    is_locality_level(rlat, rlng, None),
                    f"event|{station}|{when}",
                    program or "fish survey",
                )
            )
    return [r for r in out if r.species and reach.contains(r.lat, r.lng)]


def _rec(species, common, lat, lng, when, survey, locality, visit, source, **credit) -> _Rec:
    text = str(when) if when else None
    year = int(text[:4]) if text and text[:4].isdigit() else None
    return _Rec(
        species=(species or "").strip(),
        common_name=common,
        lat=lat,
        lng=lng,
        year=year,
        date=text,
        survey=survey,
        precise=not locality,
        visit=visit,
        source=source,
        **credit,
    )


def _visit(who, when) -> str | None:
    return f"{who}|{when}" if who and when else None


def _inat_credit(login: str | None) -> dict[str, str]:
    if not login:
        return {}
    return {
        "observer": login,
        "observer_url": f"https://www.inaturalist.org/people/{quote(login, safe='')}",
    }


# ── grading ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Graded:
    scientific: str
    common: str | None
    tier: str  # "here" | "possibly_here"
    best: _Rec

    def cite(self) -> str:
        return Provenance(
            kind=ProvenanceKind.RECORD,
            source=self.best.source,
            date=self.best.date,
            observer=self.best.observer,
            observer_url=self.best.observer_url,
        ).describe(observer_link=False)


@dataclass
class Assemblage:
    """The graded answer for one tap, plus what was withheld and why."""

    water: Water
    here: list[Graded] = field(default_factory=list)
    possibly: list[Graded] = field(default_factory=list)
    # Counted, never named.
    protected: int = 0
    no_status: int = 0
    imprecise: int = 0
    ruled_out: int = 0  # the hidden safety check; not shown to the angler
    status_missing: bool = False
    first_nations: str | None = None  # the zone's name when the tap is inside one
    jurisdiction: str = "CA-ON"


def species_at(
    db: Database,
    lat: float,
    lng: float,
    *,
    jurisdiction: str | None = None,
    today: date | None = None,
) -> Assemblage:
    """Which fish can be here: classify the water, collect its records, grade, screen."""
    from src.services.quiet_water import load_exclusions
    from src.settings import default_jurisdiction

    juris = jurisdiction or place_mod._jurisdiction_at(db, lat, lng) or default_jurisdiction()
    out = Assemblage(water=Water(None), jurisdiction=juris)
    for zone in load_exclusions(juris):
        if zone.contains(lat, lng):
            out.first_nations = zone.name
            return out
    out.water = classify_water(db, lat, lng)
    if out.water.water_class is None:
        return out
    if not has_status_data(db, juris):
        out.status_missing = True  # no species may be named without a status file
        return out

    reach = build_reach(db, lat, lng, out.water)
    records = load_records(db, reach)
    _grade(db, records, out, out.water.water_class, today or date.today())
    return out


def _species_key(scientific: str) -> str:
    return " ".join(scientific.lower().split()[:2])


def _grade(db: Database, records: list[_Rec], out: Assemblage, cls: str, today: date) -> None:
    by_species: dict[str, list[_Rec]] = {}
    for rec in records:
        by_species.setdefault(_species_key(rec.species), []).append(rec)
    recent_from = today.year - RECENT_YEARS

    merged: dict[str, tuple[list[_Rec], object]] = {}
    for key, recs in by_species.items():
        common = next((r.common_name for r in recs if r.common_name), None)
        status = _status_row(db, recs[0].species, common)
        fish = status.species.lower() if status is not None else key
        merged.setdefault(fish, ([], status))[0].extend(recs)

    for recs, status in merged.values():
        evidence = [r for r in recs if r.precise and r.year and r.year >= HISTORICAL_CUTOFF_YEAR]
        sci = recs[0].species
        common = next((r.common_name for r in recs if r.common_name), None)
        # A listed fish is counted from any record, however old or vague: the care
        # message is about what was ever recorded here, not about what is graded.
        if status is not None and status_known_listed(status):
            out.protected += 1
            continue
        if not evidence:
            vague = [r for r in recs if not r.precise]
            if any(r.year is None or r.year >= HISTORICAL_CUTOFF_YEAR for r in vague):
                out.imprecise += 1  # recorded near here, but nothing says where
            continue
        if status is None:
            out.no_status += 1
            continue
        common = status.species  # the species file's own common name
        if species_traits.ruled_out_of(sci, common, cls):
            out.ruled_out += 1
            continue

        recent = [r for r in evidence if (r.year or 0) >= recent_from]
        solid = any(r.survey for r in recent) or len({_visit_key(r) for r in recent}) >= (
            MIN_VISITS_FOR_HERE
        )
        best = max(recent if solid else evidence, key=lambda r: (r.survey, r.date or ""))
        graded = Graded(sci, common, "here" if solid else "possibly_here", best)
        (out.here if solid else out.possibly).append(graded)


def _status_row(db: Database, scientific: str, common: str | None):
    """The species file's row for a recorded fish, or None when it is not in the file."""
    try:
        return query_species_range_exact(db, common_name=common, scientific_name=scientific)
    except Exception:  # noqa: BLE001 - an unreadable file must read as "not checked", never "clear"
        logger.warning("species status lookup failed", exc_info=True)
        return None


def _visit_key(rec: _Rec) -> str:
    # A record with nothing to key a visit on stands alone.
    return rec.visit or f"{rec.lat},{rec.lng},{rec.date}"
