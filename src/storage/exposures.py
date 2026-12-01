"""Persistence and visit matching for places surfaced to an angler."""

import json
from datetime import UTC, datetime

from sqlite_utils import Database

from src.storage.pins import distance_m, stop_point


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


def record_exposure(
    db: Database,
    user_id: int,
    kind: str,
    item_ids: list[str | int],
    ranks: list[int],
    request_id: str | None = None,
) -> None:
    """Record one ordered set of items shown to a signed-in user."""
    if not item_ids:
        return
    db.execute(
        "INSERT INTO exposures(user_id, kind, item_ids, ranks, request_id) VALUES (?, ?, ?, ?, ?)",
        [user_id, kind, json.dumps(item_ids), json.dumps(ranks), request_id],
    )
    db.conn.commit()


def exposure_visits(db: Database, user_id: int, radius_m: float = 300) -> list[dict]:
    """Join each exposure to later owned stops within ``radius_m``."""
    exposures = db.execute(
        "SELECT id, kind, item_ids, ranks, shown_at, request_id FROM exposures "
        "WHERE user_id = ? ORDER BY id",
        [user_id],
    ).fetchall()
    stops = db.execute(
        "SELECT id, lat, lng, photo_lat, photo_lng, created_at FROM stops "
        "WHERE user_id = ? AND (lat IS NOT NULL OR photo_lat IS NOT NULL)",
        [user_id],
    ).fetchall()
    result = []
    for exposure in exposures:
        ids = json.loads(exposure[2])
        if exposure[1] == "pins_today":
            table, id_column, lat_column, lng_column = "pins", "id", "lat", "lng"
        elif exposure[1] in {"chat_explore", "chat_describe_place"}:
            table, id_column, lat_column, lng_column = (
                "stream_segments",
                "ogf_id",
                "centroid_lat",
                "centroid_lng",
            )
        else:
            table, id_column, lat_column, lng_column = "spots", "spot_id", "lat", "lng"
        coords = {}
        if ids:
            placeholders = ",".join("?" for _ in ids)
            for item_id, lat, lng in db.execute(
                f"SELECT {id_column}, {lat_column}, {lng_column} FROM {table} "
                f"WHERE {id_column} IN ({placeholders})",
                ids,
            ).fetchall():
                coords[str(item_id)] = (lat, lng)
        matches = {str(item_id): [] for item_id in ids}
        for stop in stops:
            if not stop[5] or _timestamp(stop[5]) <= _timestamp(exposure[4]):
                continue
            point = stop_point(dict(lat=stop[1], lng=stop[2], photo_lat=stop[3], photo_lng=stop[4]))
            if point is None:
                continue
            for item_id, target in coords.items():
                if distance_m(*point, *target) <= radius_m:
                    matches[item_id].append(stop[0])
        result.append(
            {
                "id": exposure[0],
                "kind": exposure[1],
                "item_ids": ids,
                "ranks": json.loads(exposure[3]),
                "shown_at": exposure[4],
                "request_id": exposure[5],
                "visited_item_ids": [i for i in ids if matches.get(str(i))],
                "stop_ids": sorted({s for values in matches.values() for s in values}),
            }
        )
    return result


def exposure_counts(db: Database, user_id: int) -> tuple[int, int]:
    rows = exposure_visits(db, user_id)
    shown = sum(len(row["item_ids"]) for row in rows)
    visited = sum(len(row["visited_item_ids"]) for row in rows)
    return shown, visited
