"""The detailed-data footprint, separate from coverage-check release gates."""

import math
import re

from src.services.coverage.geometry import bbox_of, pad_bbox
from src.services.stretches import load_curation

NOTICE = (
    "Detailed data covers the Toronto-Hamilton-Guelph area. "
    "Outside that area, only global records are available; access not measured here."
)
_COORDS = re.compile(r"(?<![\d.])(-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)(?![\d.])")


def detailed_bbox(db) -> tuple[float, float, float, float] | None:
    """Intersect curated extent with the measured OSM access envelope.

    The curation's fetch box includes distant, lightly built waters (even Ottawa),
    so it is not the detailed-data footprint. Road/parking points plus the access
    scorer's 30 km allowance represent the roughly 55 km home-area footprint.
    Missing inputs mean no detailed coverage, never worldwide coverage.
    """
    curation = load_curation()
    points = [
        (p.lon, p.lat)
        for stretch in curation.stretches
        if stretch.enabled
        for reach in stretch.reaches
        for p in reach.waypoints()
    ]
    curated = bbox_of([points])
    if curated is None or "access_points" not in db.table_names():
        return None
    row = db.execute(
        "SELECT MIN(lng), MIN(lat), MAX(lng), MAX(lat) FROM access_points "
        "WHERE access_type IN ('road', 'parking') AND lat IS NOT NULL AND lng IS NOT NULL "
        "AND jurisdiction = ?",
        [curation.jurisdiction],
    ).fetchone()
    if row[0] is None:
        return None
    access = pad_bbox(tuple(row), (row[1] + row[3]) / 2, 30_000)
    box = (
        max(curated[0], access[0]),
        max(curated[1], access[1]),
        min(curated[2], access[2]),
        min(curated[3], access[3]),
    )
    return box if box[0] <= box[2] and box[1] <= box[3] else None


def coverage_notice(db, lat: float, lng: float) -> str | None:
    """A caveat for a point, without filtering records or gating access."""
    box = detailed_bbox(db)
    inside = (
        math.isfinite(lat)
        and math.isfinite(lng)
        and box is not None
        and box[0] <= lng <= box[2]
        and box[1] <= lat <= box[3]
    )
    return None if inside else NOTICE


def coach_notice(db, message: str) -> str | None:
    """Read explicit coordinates, including the coach's existing map-place sentence."""
    match = _COORDS.search(message)
    if match:
        return coverage_notice(db, float(match[1]), float(match[2]))
    return None
