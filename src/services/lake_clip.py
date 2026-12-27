"""Keep rivers on land: clip river lines and check curated points against lake outlines.

The OHN trace of a river does not stop at its mouth. At the mouth the largest channel is
the lake's virtual flow line, so a traced stretch runs on across open water, and a curated
mouth copied from the trace's downstream end lands in the lake (Sixteen Mile 1.7 km, Bronte
2.3 km, Rouge 4.4 km of line). This module holds the one rule that fixes that for any river:

- a line is cut where it goes deeper than `LINE_CLIP_DEPTH_M` into a lake outline;
- a curated mouth or reach endpoint deeper than `OFFSHORE_TOLERANCE_M` is rejected;
- the lake mouth belongs where the retained line crosses the outline.

The tolerances are the Ontario audit's own (a mouth pin more than 500 m offshore, line more
than 150 m deep in the lake), so a build that passes here passes the audit.

Depth is measured in a local metric frame (an equirectangular projection at each polygon's
own latitude). That is accurate to a few metres at the scale of a harbour, which is what a
500 m tolerance needs, and it needs no projection library.
"""

import logging
import math
from dataclasses import dataclass

from shapely import affinity
from shapely.geometry import LineString, MultiLineString, Point, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from src.services.geometry_utils import M_PER_DEG, polygons_of

logger = logging.getLogger(__name__)

# A curated mouth or reach endpoint more than this far inside a lake outline is rejected.
OFFSHORE_TOLERANCE_M = 500.0
# A river line is cut where it goes deeper than this into a lake. Generalised OHN lines hug
# the shore within a few tens of metres, so a shallower cut would eat real river.
LINE_CLIP_DEPTH_M = 120.0
# A stretch with more than this much line deeper than LINE_CLIP_DEPTH_M fails the gate.
LINE_IN_LAKE_TOLERANCE_M = 150.0


@dataclass
class _Lake:
    name: str
    lonlat: BaseGeometry  # (Multi)Polygon in degrees
    metric: BaseGeometry  # the same, in metres
    cos_lat: float


def _to_metric(geom, cos_lat: float):
    return affinity.scale(geom, xfact=M_PER_DEG * cos_lat, yfact=M_PER_DEG, origin=(0, 0))


def _to_lonlat(geom, cos_lat: float):
    return affinity.scale(
        geom, xfact=1.0 / (M_PER_DEG * cos_lat), yfact=1.0 / M_PER_DEG, origin=(0, 0)
    )


class LakeShapes:
    """The lake outlines a build clips against, by lake name."""

    def __init__(self, outlines: dict[str, dict]):
        self.lakes: list[_Lake] = []
        for name, geometry in outlines.items():
            parts = polygons_of(shape(geometry))
            if not parts:
                continue
            union = parts[0] if len(parts) == 1 else shape(geometry)
            if not union.is_valid:
                union = union.buffer(0)
            cos_lat = math.cos(math.radians(union.representative_point().y))
            self.lakes.append(_Lake(name, union, _to_metric(union, cos_lat), cos_lat))

    def __bool__(self) -> bool:
        return bool(self.lakes)

    def depth_inside_m(self, lon: float, lat: float) -> float:
        """How far inside any lake outline the point is, in metres; 0 when it is not."""
        point = Point(lon, lat)
        deepest = 0.0
        for lake in self.lakes:
            if not lake.lonlat.contains(point):
                continue
            depth = lake.metric.boundary.distance(_to_metric(point, lake.cos_lat))
            deepest = max(deepest, depth)
        return deepest

    def clip(self, geometry: dict, depth_m: float = LINE_CLIP_DEPTH_M) -> tuple[dict | None, float]:
        """Cut a GeoJSON line where it goes deeper than `depth_m` into a lake.

        Returns the line that remains (None when nothing does) and the metres removed.
        """
        line = shape(geometry)
        removed = 0.0
        for lake in self.lakes:
            if not line.intersects(lake.lonlat):
                continue
            line_m = _to_metric(line, lake.cos_lat)
            deep = lake.metric.buffer(-depth_m)
            if deep.is_empty:
                continue
            kept_m = line_m.difference(deep)
            removed += max(line_m.length - kept_m.length, 0.0)
            if kept_m.is_empty:
                return None, removed
            line = _to_lonlat(kept_m, lake.cos_lat)
        if removed <= 0.0:
            return geometry, 0.0
        return _line_geojson(line), removed

    def line_inside_m(self, geometry: dict, depth_m: float = LINE_CLIP_DEPTH_M) -> float:
        """Metres of a line deeper than `depth_m` inside a lake: what `clip` would remove."""
        return self.clip(geometry, depth_m)[1]

    def crossing(self, geometry: dict) -> tuple[float, float] | None:
        """(lon, lat) where the line meets a lake outline on its way in, or None.

        A line that never reaches a lake has no crossing. Of several, the one at the
        end of the longest run of line inside a lake is the river's mouth; a small
        bay's edge is not.
        """
        line = shape(geometry)
        best: tuple[float, tuple[float, float]] | None = None
        for lake in self.lakes:
            inside = line.intersection(lake.lonlat)
            if inside.is_empty:
                continue
            parts = list(inside.geoms) if hasattr(inside, "geoms") else [inside]
            for part in parts:
                if not isinstance(part, LineString) or part.is_empty:
                    continue
                run_m = _to_metric(part, lake.cos_lat).length
                for end in (Point(part.coords[0]), Point(part.coords[-1])):
                    on_edge = lake.lonlat.boundary.distance(end) * M_PER_DEG * lake.cos_lat < 5.0
                    if on_edge and (best is None or run_m > best[0]):
                        best = (run_m, (end.x, end.y))
        return None if best is None else best[1]

    def nearest_shore(self, lon: float, lat: float) -> tuple[float, float] | None:
        """The point on a lake outline nearest to a point inside it, as (lon, lat)."""
        point = Point(lon, lat)
        for lake in self.lakes:
            if lake.lonlat.contains(point):
                edge = nearest_points(lake.lonlat.boundary, point)[0]
                return (edge.x, edge.y)
        return None


def _line_geojson(line) -> dict:
    if isinstance(line, MultiLineString) and len(line.geoms) == 1:
        line = line.geoms[0]
    geo = mapping(line)

    def r(c):
        if isinstance(c[0], (int, float)):
            return [round(c[0], 5), round(c[1], 5)]
        return [r(x) for x in c]

    return {"type": geo["type"], "coordinates": r(list(geo["coordinates"]))}
