"""SQLite database setup for trips and future tables."""

import logging
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlite_utils import Database

# Keep hosted data on the persistent volume selected by DATA_DIR.
DB_PATH = Path(os.environ.get("DATA_DIR", "data")) / "fishing.db"

logger = logging.getLogger(__name__)


BUSY_TIMEOUT_MS = 5000


def get_db(path: Path | None = None) -> Database:
    """Open the database and set this connection's pragmas. Nothing else.

    No schema check and no migrations: those run once, at deploy (`fishbot
    migrate`) and at startup (the API's lifespan), through `migrate`. This used to
    run every migration on every call, nine of them writes, so a request failed
    with "database is locked" whenever anything else held the write lock for
    longer than the 10 s default wait. Opening is now a read-only act.
    """
    p = path or DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    db = Database(p)
    _configure_connection(db)
    return db


def _configure_connection(db: Database) -> None:
    """Per-connection settings. `busy_timeout` goes first so the rest can wait for a lock.

    WAL lets readers carry on while one writer commits, which is the difference
    between a long ingest slowing a request and failing it. The journal mode is
    stored in the file, so setting it on an already-WAL database is a no-op;
    only the first open after the switch needs the file to itself.
    """
    conn = db.conn
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError as exc:
        # Not fatal: the database works in its current mode. But a deploy that
        # leaves this failing is a database still serving without WAL, so say so.
        logger.warning("could not switch the database to WAL (%s); `fishbot migrate` retries", exc)
    conn.execute("PRAGMA synchronous = NORMAL")


def _ensure_fish_surveys(db: Database) -> None:
    """Create the fish_surveys table. Idempotent.

    (station_name, visit_date) is the sampling-event key and is indexed as
    such: grouping by it is what turns a list of catches into an event with
    known effort, from which an absence can be read.
    """
    if "fish_surveys" not in db.table_names():
        db.execute("""
            CREATE TABLE IF NOT EXISTS fish_surveys (
                record_id               TEXT PRIMARY KEY,
                survey_program          TEXT NOT NULL,
                station_name            TEXT NOT NULL,
                visit_date              TEXT,
                sample_year             INTEGER,
                watershed               TEXT,
                subwatershed            TEXT,
                lat                     REAL,
                lng                     REAL,
                jurisdiction            TEXT NOT NULL,
                species_common_name     TEXT NOT NULL,
                species_scientific_name TEXT,
                total_count             INTEGER,
                total_weight_g          REAL,
                sampling_protocol       TEXT,
                source_url              TEXT,
                ingested_at             TEXT
            )
        """)
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_fish_surveys_event "
            "ON fish_surveys(station_name, visit_date)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_fish_surveys_coords ON fish_surveys(lat, lng)")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_fish_surveys_species "
            "ON fish_surveys(species_common_name)"
        )
        db.conn.commit()


def _ensure_fishing_stretches(db: Database) -> None:
    """Create the explore map's Level 1 tables. Idempotent.

    stretch_segments is keyed on ogf_id alone: an OHN segment belongs to at
    most one stretch. Two stretches drawn over the same water would show the
    map two overlapping lines and leave a later step not knowing which
    stretch a confluence on that water belongs to.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS fishing_stretches (
            stretch_id          TEXT PRIMARY KEY,
            name                TEXT NOT NULL,
            river               TEXT NOT NULL,
            region              TEXT,
            jurisdiction        TEXT NOT NULL,
            length_km           REAL NOT NULL,
            segment_count       INTEGER NOT NULL,
            geometry_geojson    TEXT NOT NULL,
            bbox_min_lng        REAL NOT NULL,
            bbox_min_lat        REAL NOT NULL,
            bbox_max_lng        REAL NOT NULL,
            bbox_max_lat        REAL NOT NULL,
            centroid_lat        REAL NOT NULL,
            centroid_lng        REAL NOT NULL,
            sort_order          INTEGER NOT NULL DEFAULT 0,
            notes               TEXT,
            source              TEXT NOT NULL,
            built_at            TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stretch_segments (
            ogf_id              INTEGER PRIMARY KEY,
            stretch_id          TEXT NOT NULL REFERENCES fishing_stretches(stretch_id),
            jurisdiction        TEXT NOT NULL,
            seq                 INTEGER NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_fishing_stretches_jurisdiction "
        "ON fishing_stretches(jurisdiction)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_stretch_segments_stretch ON stretch_segments(stretch_id)"
    )
    _ensure_stretch_anchors(db)
    _ensure_spots(db)
    db.conn.commit()


def _ensure_stretch_anchors(db: Database) -> None:
    """Create the explore map's Level 2 tables. Idempotent.

    An anchor belongs to one stretch. The same dam can sit at the end of one
    stretch and the start of the next, so it is two rows with two ids; the
    shared real-world identity is `source_ref`.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS stretch_anchors (
            anchor_id           TEXT PRIMARY KEY,
            stretch_id          TEXT NOT NULL REFERENCES fishing_stretches(stretch_id),
            jurisdiction        TEXT NOT NULL,
            anchor_type         TEXT NOT NULL,
            subtype             TEXT,
            name                TEXT,
            lat                 REAL NOT NULL,
            lng                 REAL NOT NULL,
            source              TEXT NOT NULL,
            source_ref          TEXT NOT NULL,
            ogf_id              INTEGER,
            snap_distance_m     REAL,
            attributes_json     TEXT NOT NULL DEFAULT '{}',
            built_at            TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stretch_segment_lines (
            ogf_id              INTEGER PRIMARY KEY,
            stretch_id          TEXT NOT NULL REFERENCES fishing_stretches(stretch_id),
            jurisdiction        TEXT NOT NULL,
            name                TEXT,
            geometry_geojson    TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS stretch_osm_coverage (
            stretch_id          TEXT PRIMARY KEY,
            jurisdiction        TEXT NOT NULL,
            status              TEXT NOT NULL,
            detail              TEXT NOT NULL DEFAULT '',
            checked_at          TEXT NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_stretch_anchors_stretch ON stretch_anchors(stretch_id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_stretch_segment_lines_stretch "
        "ON stretch_segment_lines(stretch_id)"
    )


def _ensure_spots(db: Database) -> None:
    """Create the explore map's spots table. Idempotent.

    Spots are derived from stretch_anchors and rebuilt wholesale, so there is no
    foreign key: a spot's water_id is context, and its id is built from
    coordinates so it survives a stretch being renamed or rebuilt. The anchors it
    was merged from are named in sources_json.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS spots (
            spot_id              TEXT PRIMARY KEY,
            kind                 TEXT NOT NULL,
            jurisdiction         TEXT NOT NULL,
            lat                  REAL NOT NULL,
            lng                  REAL NOT NULL,
            water_id             TEXT,
            water_name           TEXT,
            water_body_id        TEXT,
            also_on_water_body_ids_json TEXT NOT NULL DEFAULT '[]',
            title                TEXT NOT NULL,
            subtitle             TEXT,
            tier                 INTEGER NOT NULL,
            structure_type       TEXT NOT NULL,
            structure_attrs_json TEXT NOT NULL DEFAULT '{}',
            signals_json         TEXT NOT NULL DEFAULT '{}',
            getting_there_json   TEXT NOT NULL DEFAULT '[]',
            bridges_json         TEXT NOT NULL DEFAULT '[]',
            sources_json         TEXT NOT NULL DEFAULT '[]',
            built_at             TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_spots_jurisdiction ON spots(jurisdiction, kind)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_spots_position ON spots(lat, lng)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_spots_water ON spots(water_id)")
    # Spots stored before water bodies existed lack these two columns. Nothing is
    # backfilled: they are rows of a derived table, and the next build fills both.
    for col, decl in (
        ("water_body_id", "TEXT"),
        ("also_on_water_body_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("getting_there_status", "TEXT NOT NULL DEFAULT 'unknown'"),
    ):
        try:
            db.execute(f"ALTER TABLE spots ADD COLUMN {col} {decl}")
        except Exception:
            pass  # column already exists
    db.execute("CREATE INDEX IF NOT EXISTS idx_spots_water_body ON spots(water_body_id)")
    _ensure_water_bodies(db)
    _ensure_shoreline_features(db)


def _ensure_water_bodies(db: Database) -> None:
    """Create the water_bodies table. Idempotent.

    Derived from the curated stretches and the spot classifier's lake names and
    rebuilt wholesale with the spots, so there is no foreign key: a spot's
    water_body_id is read back, and the build writes both in one transaction.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS water_bodies (
            water_body_id  TEXT PRIMARY KEY,
            jurisdiction   TEXT NOT NULL,
            name           TEXT,
            name_source    TEXT NOT NULL,
            type           TEXT NOT NULL,
            geometry_geojson TEXT,
            geometry_source  TEXT NOT NULL,
            bbox_min_lng   REAL,
            bbox_min_lat   REAL,
            bbox_max_lng   REAL,
            bbox_max_lat   REAL,
            stretch_ids_json TEXT NOT NULL DEFAULT '[]',
            attributes_json  TEXT NOT NULL DEFAULT '{}',
            built_at       TEXT NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_water_bodies_jurisdiction "
        "ON water_bodies(jurisdiction, type)"
    )


def _ensure_shoreline_features(db: Database) -> None:
    """Create the shoreline_features table. Idempotent.

    The inlets, outlets, islands, points and peninsulas derived from a lake's
    outline (services/shoreline_features.py), plus the drop-offs and humps
    derived from a lake's bathymetry (services/bathymetry.py) and the piers,
    breakwaters and harbours OpenStreetMap maps on its shore. Rebuilt wholesale
    with the water bodies, in the same transaction, so a water body never points
    at a feature the rebuild removed. No foreign key, for the same reason as
    water_bodies.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS shoreline_features (
            feature_id       TEXT PRIMARY KEY,
            water_body_id    TEXT NOT NULL,
            jurisdiction     TEXT NOT NULL,
            kind             TEXT NOT NULL,
            name             TEXT,
            geometry_geojson TEXT NOT NULL,
            source           TEXT,
            source_date      TEXT,
            provenance       TEXT NOT NULL,
            derivation       TEXT NOT NULL,
            note             TEXT,
            attributes_json  TEXT NOT NULL DEFAULT '{}',
            area_m2          REAL,
            length_m         REAL,
            built_at         TEXT NOT NULL
        )
    """)
    # A database written before bathymetry has no attributes column.
    if "attributes_json" not in {c.name for c in db["shoreline_features"].columns}:
        db.execute(
            "ALTER TABLE shoreline_features ADD COLUMN attributes_json TEXT NOT NULL DEFAULT '{}'"
        )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_shoreline_features_water "
        "ON shoreline_features(water_body_id, kind)"
    )
    _ensure_bathymetry_contours(db)


def _ensure_hydro_segments(db: Database) -> None:
    """Create the hydro_segments table and its R*Tree companion. Idempotent.

    The stream network on disk, so a build loads one stretch's neighbourhood from
    the R*Tree instead of the whole region into memory. Keyed by
    (segment_source, seg_id) because two sources can publish the same native id.
    Nodes are int64 (services.hydro_nodes); upstream_km stays NULL until
    accumulated. Nothing here is specific to a jurisdiction.

    hydro_segments_rtree is keyed by the table's rowid and kept in step by
    triggers, so a plain INSERT, DELETE or bbox UPDATE can never leave it stale (an
    upstream_km update, the bulk case, leaves it alone). Write
    with `INSERT ... ON CONFLICT(segment_source, seg_id) DO UPDATE` to replace a
    segment: `INSERT OR REPLACE` gives the row a new rowid and (without
    recursive_triggers) leaves the old R*Tree entry behind. An orphaned entry is
    harmless to a join on rowid but wastes space.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS hydro_segments (
            jurisdiction      TEXT NOT NULL,
            segment_source    TEXT NOT NULL,
            seg_id            INTEGER NOT NULL,
            start_node        INTEGER NOT NULL,
            end_node          INTEGER NOT NULL,
            length_m          REAL NOT NULL,
            name              TEXT,
            flow_verified     INTEGER NOT NULL,
            is_waterbody_path INTEGER NOT NULL DEFAULT 0,
            upstream_km       REAL,
            tile_key          TEXT,
            geom              BLOB NOT NULL,
            min_lon           REAL NOT NULL,
            max_lon           REAL NOT NULL,
            min_lat           REAL NOT NULL,
            max_lat           REAL NOT NULL,
            PRIMARY KEY (segment_source, seg_id)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_hydro_segments_start "
        "ON hydro_segments(segment_source, start_node)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_hydro_segments_end "
        "ON hydro_segments(segment_source, end_node)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_hydro_segments_tile "
        "ON hydro_segments(segment_source, tile_key)"
    )
    db.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS hydro_segments_rtree "
        "USING rtree(id, min_lon, max_lon, min_lat, max_lat)"
    )
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS hydro_segments_rtree_ai
        AFTER INSERT ON hydro_segments BEGIN
            INSERT INTO hydro_segments_rtree(id, min_lon, max_lon, min_lat, max_lat)
            VALUES (new.rowid, new.min_lon, new.max_lon, new.min_lat, new.max_lat);
        END
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS hydro_segments_rtree_au
        AFTER UPDATE OF min_lon, max_lon, min_lat, max_lat ON hydro_segments BEGIN
            DELETE FROM hydro_segments_rtree WHERE id = old.rowid;
            INSERT INTO hydro_segments_rtree(id, min_lon, max_lon, min_lat, max_lat)
            VALUES (new.rowid, new.min_lon, new.max_lon, new.min_lat, new.max_lat);
        END
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS hydro_segments_rtree_ad
        AFTER DELETE ON hydro_segments BEGIN
            DELETE FROM hydro_segments_rtree WHERE id = old.rowid;
        END
    """)


def _ensure_bathymetry_contours(db: Database) -> None:
    """Create the bathymetry_contours table. Idempotent.

    The raw LIO Bathymetry depth lines a lake's drop-offs and humps are derived
    from — stored so those features can name the contours behind them and the
    survey facts stay with the shape. Rebuilt wholesale with the shoreline
    features, in the same transaction, so a feature never cites a contour the
    rebuild removed. No foreign key, for the same reason as water_bodies.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS bathymetry_contours (
            ogf_id               INTEGER PRIMARY KEY,
            water_body_id        TEXT,
            jurisdiction         TEXT NOT NULL,
            depth_m              REAL NOT NULL,
            survey_method        TEXT,
            survey_date          TEXT,
            creation_methodology TEXT,
            location_accuracy    TEXT,
            geometry_geojson     TEXT NOT NULL,
            source               TEXT,
            licence              TEXT,
            built_at             TEXT
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_bathymetry_contours_water "
        "ON bathymetry_contours(water_body_id)"
    )


def migrate_session_conditions_gauge(db: Database) -> None:
    """Add the gauge snapshot columns to session_conditions, and repair user_id.

    Idempotent. The snapshot columns hold the nearest WSC gauge's reading as it
    was when the trip was logged: flow and level with the station, its distance
    and the time the gauge reported. Trips logged earlier have none and are not
    backfilled here.

    The repair: enrich_session_conditions never wrote user_id, so every row got
    the column default of 1. A row's owner is its session's owner, so any row
    that disagrees is set from the session. A row whose session is gone keeps
    what it has.
    """
    if "session_conditions" not in db.table_names():
        return
    have = {c.name for c in db["session_conditions"].columns}
    for name, decl in (
        ("flow_cms", "REAL"),
        ("flow_trend", "TEXT"),
        ("level_m", "REAL"),
        ("gauge_station_id", "TEXT"),
        ("gauge_station_name", "TEXT"),
        ("gauge_dist_km", "REAL"),
        ("gauge_observed_at", "TEXT"),
    ):
        if name not in have:
            db.execute(f"ALTER TABLE session_conditions ADD COLUMN {name} {decl}")
    if "user_id" in have and "sessions" in db.table_names():
        db.execute(
            "UPDATE session_conditions SET user_id = "
            "(SELECT s.user_id FROM sessions s WHERE s.id = session_conditions.session_id) "
            "WHERE EXISTS (SELECT 1 FROM sessions s WHERE s.id = session_conditions.session_id "
            "AND s.user_id IS NOT NULL "
            "AND s.user_id IS NOT session_conditions.user_id)"
        )
    db.conn.commit()


def migrate_species_images(db: Database) -> None:
    """Create the species reference-image table. Idempotent; filled by `sync-species-images`."""
    from src.storage.species_images import ensure_table

    ensure_table(db)


def migrate_pins(db: Database) -> None:
    """Create the Personal-map pin tables and the trip rating/time columns.

    Idempotent. Nothing is backfilled: no stop is auto-pinned, and trips
    logged before this have no rating and no start or end time.
    """
    from src.storage.pins import ensure_tables

    ensure_tables(db)


def migrate_weed_reports(db: Database) -> None:
    """Create the weed_reports table. Idempotent. Nothing is backfilled: weed edges
    are only ever reported by a person, never derived from other data."""
    from src.storage.weed_reports import ensure_tables

    ensure_tables(db)


def migrate_user_patterns(db: Database) -> None:
    """Create the derived-user-layer cache. Idempotent.

    Nothing is backfilled and nothing needs to be: a miss recomputes. The
    table holds no facts of its own, only a cached derivation of the stops
    table, so dropping it costs time and never answers.
    """
    from src.storage.user_patterns import ensure_table

    ensure_table(db)


def migrate_stops(db: Database) -> None:
    """Add columns to stops table. Idempotent."""
    new_columns = [
        ("party_species_caught", "TEXT"),
        ("time_of_day", "TEXT"),
        ("hour_of_day", "INTEGER"),
        ("photo_lat", "REAL"),
        ("photo_lng", "REAL"),
        ("photo_taken_at", "TEXT"),
        ("photo_url", "TEXT"),
    ]
    for col_name, col_type in new_columns:
        try:
            db.execute(f"ALTER TABLE stops ADD COLUMN {col_name} {col_type}")
        except Exception:
            pass  # column already exists


def migrate_catches_species_confirmation(db: Database) -> None:
    """Add species-confirmation columns to catches. Idempotent.

    species_confirmed gates whether a catch's species has been reviewed by
    the user — text-parsed and photo-suggested species are never committed
    as fact without this going forward. suggested_species preserves what was
    suggested (source + confidence) alongside what the user actually
    confirmed, for future model fine-tuning.

    Catches that already existed before this migration ran were logged under
    the old always-commit behavior and the user already accepted them —
    they're grandfathered to confirmed=1 once, here, rather than retroactively
    vanishing from FishDex the moment this migration lands.
    """
    if "species_confirmed" in {c.name for c in db["catches"].columns}:
        return  # already migrated
    new_columns = [
        ("species_confirmed", "INTEGER DEFAULT 0"),
        ("suggested_species", "TEXT"),
        ("confirmed_at", "TEXT"),
    ]
    for col_name, col_type in new_columns:
        try:
            db.execute(f"ALTER TABLE catches ADD COLUMN {col_name} {col_type}")
        except Exception:
            pass  # column already exists
    db.execute("UPDATE catches SET species_confirmed = 1 WHERE species_confirmed = 0")


def migrate_catches_biggest_size_cm(db: Database) -> None:
    """Add the structured biggest_size_cm column to catches. Idempotent.

    The multi-catch logging UI's size field lands here, normalized to
    centimeters (see trip_logger.parse_size_to_cm), separate from the
    legacy free-text biggest_size column that no earlier input path ever
    populated — keeps the two from colliding on format (numbers vs. "14 in").
    """
    if "biggest_size_cm" in {c.name for c in db["catches"].columns}:
        return  # already migrated
    try:
        db.execute("ALTER TABLE catches ADD COLUMN biggest_size_cm REAL")
    except Exception:
        pass  # column already exists


def migrate_catches_caught_at(db: Database) -> None:
    """Add the fast-tally logging UI's per-catch timestamp column to
    catches. Idempotent.

    Distinct from created_at: created_at is fixed to whenever the whole
    session's INSERT transaction runs at submit time (there is no
    incremental/live persistence — see log_session), so every catch in a
    multi-hour live session would otherwise share virtually the same
    created_at. caught_at carries the actual tap time from the client.
    """
    if "caught_at" in {c.name for c in db["catches"].columns}:
        return  # already migrated
    try:
        db.execute("ALTER TABLE catches ADD COLUMN caught_at TEXT")
    except Exception:
        pass  # column already exists


def migrate_behavioral_insights(db: Database) -> None:
    """Add location and recommendation fields to behavioral_insights.

    Safe to run multiple times — skips columns that already exist.
    """
    new_columns = [
        ("lat", "REAL"),
        ("lng", "REAL"),
        ("recommendation", "TEXT"),
        ("condition_season", "TEXT"),
        ("location_name", "TEXT"),
    ]
    for col_name, col_type in new_columns:
        try:
            db.execute(f"ALTER TABLE behavioral_insights ADD COLUMN {col_name} {col_type}")
        except Exception:
            pass


def _create_baseline_schema(db: Database) -> None:
    """Migration 1: every table the app had before migrations were numbered. Idempotent."""
    if "trips" not in db.table_names():
        db["trips"].create(
            {
                "id": int,
                "status": str,
                "date": str,
                "planned_for": str,
                "jurisdiction": str,
                "location_name": str,
                "lat": float,
                "lng": float,
                "species_caught": str,
                "conditions": str,
                "gear_used": str,
                "notes": str,
                "what_worked": str,
                "what_didnt": str,
                "created_at": str,
                "updated_at": str,
            },
            pk="id",
        )

    if "observations" not in db.table_names():
        db["observations"].create(
            {
                "observation_id": int,
                "species": str,
                "common_name": str,
                "taxon_id": int,
                "lat": float,
                "lng": float,
                "observed_on": str,
                "quality_grade": str,
                "photo_url": str,
                "observer": str,
                "place_guess": str,
                "jurisdiction": str,
                "ingested_at": str,
                "geoprivacy": str,
                "is_obscured": int,
                "obscuration_radius_km": float,
            },
            pk="observation_id",
        )
    else:
        # Migrate existing observations table — add geoprivacy columns if absent
        obs_cols = {c.name for c in db["observations"].columns}
        if "geoprivacy" not in obs_cols:
            db["observations"].add_column("geoprivacy", str, not_null_default="open")
        if "is_obscured" not in obs_cols:
            db["observations"].add_column("is_obscured", int, not_null_default=0)
        if "obscuration_radius_km" not in obs_cols:
            db["observations"].add_column("obscuration_radius_km", float)

    if "recommendations" not in db.table_names():
        db["recommendations"].create(
            {
                "id": int,
                "timestamp": str,
                "species": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "conditions_json": str,
                "recommendation_json": str,
                "was_used": int,
                "trip_id": int,
            },
            pk="id",
        )

    if "gbif_observations" not in db.table_names():
        db["gbif_observations"].create(
            {
                "gbif_key": int,
                "species": str,
                "common_name": str,
                "taxon_key": int,
                "lat": float,
                "lng": float,
                "observed_on": str,
                "country_code": str,
                "dataset_name": str,
                "basis_of_record": str,
                "coordinate_uncertainty_m": float,
                "jurisdiction": str,
                "ingested_at": str,
            },
            pk="gbif_key",
        )

    if "behavioral_insights" not in db.table_names():
        db["behavioral_insights"].create(
            {
                "id": int,
                "species": str,
                "condition_type": str,
                "condition_context": str,
                "conclusion": str,
                "confidence": str,
                "source_type": str,
                "source_detail": str,
                "evidence_count": int,
                "version": int,
                "is_current": int,
                "contradicted_by": int,
                "user_verified": int,
                "jurisdiction": str,
                "lat": float,
                "lng": float,
                "recommendation": str,
                "condition_season": str,
                "location_name": str,
                "last_validated": str,
                "created_at": str,
            },
            pk="id",
        )

    if "water_features" not in db.table_names():
        db["water_features"].create(
            {
                "osm_id": str,
                "feature_type": str,
                "name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "area_m2": float,
                "tags": str,
                "fetched_at": str,
            },
            pk="osm_id",
        )

    if "access_points" not in db.table_names():
        db["access_points"].create(
            {
                "osm_id": str,
                "access_type": str,
                "name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "tags": str,
                "fetched_at": str,
            },
            pk="osm_id",
        )

    if "stream_gauge_readings" not in db.table_names():
        db["stream_gauge_readings"].create(
            {
                "id": int,
                "station_id": str,
                "station_name": str,
                "river_name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "water_level_m": float,
                "discharge_cms": float,
                "level_trend": str,
                "discharge_trend": str,
                "level_grade": str,
                "reading_datetime": str,
                "fetched_at": str,
            },
            pk="id",
        )
        db["stream_gauge_readings"].create_index(
            ["station_id", "reading_datetime"], unique=True, if_not_exists=True
        )

    if "stocking_records" not in db.table_names():
        db["stocking_records"].create(
            {
                "record_id": str,
                "waterbody_name": str,
                "waterbody_code": str,
                "municipality": str,
                "county": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "species": str,
                "species_code": str,
                "year": int,
                "month": int,
                "quantity": int,
                "life_stage": str,
                "stocking_purpose": str,
                "stocked_at": str,
            },
            pk="record_id",
        )

    if "species_ranges" not in db.table_names():
        db["species_ranges"].create(
            {
                "species": str,
                "scientific_name": str,
                "native_to_ontario": int,
                "native_to_great_lakes": int,
                "introduced": int,
                "extirpated_from_ontario": int,
                "general_range": str,
                "habitat_notes": str,
                "jurisdictions_present": str,  # JSON array
                "sara_status": str,
                "ontario_status": str,
                "cosewic_status": str,
                "fishing_notes": str,
                "last_updated": str,
            },
            pk="species",
        )

    if "reddit_posts" not in db.table_names():
        db["reddit_posts"].create(
            {
                "post_id": str,
                "subreddit": str,
                "post_type": str,
                "title": str,
                "body": str,
                "url": str,
                "author": str,
                "score": int,
                "num_comments": int,
                "parent_post_id": str,
                "created_utc": str,
                "extracted_species": str,  # JSON array
                "extracted_locations": str,  # JSON array
                "jurisdiction": str,
                "ingested_at": str,
            },
            pk="post_id",
        )

    if "reddit_posts_fts" not in db.table_names():
        db["reddit_posts"].enable_fts(["title", "body"], create_triggers=True)
        db["reddit_posts"].populate_fts(["title", "body"])

    if "stream_segments" not in db.table_names():
        db["stream_segments"].create(
            {
                "ogf_id": int,
                "watercourse_type": str,
                "name": str,
                "flow_verified": int,  # 0 or 1
                "permanency": str,
                "flow_classification": str,
                "length_m": float,
                "geom_wkt": str,
                "start_node": str,
                "end_node": str,
                "jurisdiction": str,
                "ingested_at": str,
                # Spatial columns filled at ingest from geom_wkt; feed the R*Tree.
                "min_lon": float,
                "max_lon": float,
                "min_lat": float,
                "max_lat": float,
                "centroid_lat": float,
                "centroid_lng": float,
            },
            pk="ogf_id",
        )
        db["stream_segments"].create_index(["name"], if_not_exists=True)
        db["stream_segments"].create_index(["start_node"], if_not_exists=True)
        db["stream_segments"].create_index(["end_node"], if_not_exists=True)
    if "barriers" not in db.table_names():
        db["barriers"].create(
            {
                "ogf_id": int,
                "barrier_type": str,
                "geom_wkt": str,
                "nearest_segment_ogf_id": int,
                "snap_distance_m": float,
                "jurisdiction": str,
                "ingested_at": str,
            },
            pk="ogf_id",
        )

    if "regulation_chunks" not in db.table_names():
        db["regulation_chunks"].create(
            {
                "zone": int,
                # "" for a zone chunk; the section name for province-wide rules,
                # which use zone 0. Part of the key so several can coexist.
                "section": str,
                "jurisdiction": str,
                "regulation_year": int,
                "raw_text": str,
                "char_count": int,
                "source_url": str,
                "ingested_at": str,
            },
            pk=["zone", "section", "jurisdiction", "regulation_year"],
        )

    if "water_quality_readings" not in db.table_names():
        db["water_quality_readings"].create(
            {
                "record_id": str,
                "station_id": str,
                "station_name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "sampled_at": str,
                "do_mgl": float,
                "ph": float,
                "temp_c": float,
                "conductivity_us_cm": float,
                "turbidity_fnu": float,
            },
            pk="record_id",
        )
        db["water_quality_readings"].create_index(["station_id"], if_not_exists=True)
        db["water_quality_readings"].create_index(["sampled_at"], if_not_exists=True)

    if "bird_observations" not in db.table_names():
        db["bird_observations"].create(
            {
                "obs_id": str,
                "species_code": str,
                "common_name": str,
                "scientific_name": str,
                "lat": float,
                "lng": float,
                "observed_on": str,
                "how_many": int,
                "location_name": str,
                "jurisdiction": str,
                "piscivore_significance": str,
                "fetched_at": str,
            },
            pk="obs_id",
        )
        db["bird_observations"].create_index(["species_code"], if_not_exists=True)
        db["bird_observations"].create_index(["observed_on"], if_not_exists=True)

    if "stream_temperature_readings" not in db.table_names():
        db["stream_temperature_readings"].create(
            {
                "station_id": str,
                "station_name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "year": int,
                "month": int,
                "mean_temp_c": float,
                "max_temp_c": float,
                "min_temp_c": float,
                "days_measured": int,
            },
            pk=["station_id", "year", "month"],
        )

    if "stream_temperature_summaries" not in db.table_names():
        db["stream_temperature_summaries"].create(
            {
                "station_id": str,
                "station_name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "summer_mean_c": float,
                "summer_max_c": float,
                "thermal_regime": str,
                "years_of_data": int,
                "species_notes": str,
            },
            pk="station_id",
        )

    if "crown_land" not in db.table_names():
        db["crown_land"].create(
            {
                "crown_id": str,
                "land_use_type": str,
                "geom_wkt": str,
                "centroid_lat": float,
                "centroid_lng": float,
                "bbox_minx": float,
                "bbox_miny": float,
                "bbox_maxx": float,
                "bbox_maxy": float,
                "fetched_at": str,
            },
            pk="crown_id",
        )

    # No sdm_predictions table. Nothing writes it since train-sdm stopped
    # persisting predictions, and nothing has read it since the exploration
    # path that rendered model output as "Recorded nearby" was deleted.
    # Creating it on every fresh clone would advertise a store that does not
    # exist. Existing databases keep their empty copy; it is inert.

    if "dismissed_segments" not in db.table_names():
        db["dismissed_segments"].create(
            {
                "user_id": int,
                "ogf_id": int,
                "dismissed_at": str,
                "reason": str,
            },
            pk=("user_id", "ogf_id"),
        )

    if "critical_habitat" not in db.table_names():
        db["critical_habitat"].create(
            {
                "habitat_id": str,
                "species_name": str,
                "species_common_name": str,
                "habitat_type": str,
                "jurisdiction": str,
                "geom_centroid_lat": float,
                "geom_centroid_lng": float,
                "sara_status": str,
                "source": str,
                "ingested_at": str,
            },
            pk="habitat_id",
        )
        db["critical_habitat"].create_index(["jurisdiction"], if_not_exists=True)
        db["critical_habitat"].create_index(
            ["geom_centroid_lat", "geom_centroid_lng"], if_not_exists=True
        )

    if "tidal_readings" not in db.table_names():
        db["tidal_readings"].create(
            {
                "record_id": str,
                "station_id": str,
                "station_name": str,
                "lat": float,
                "lng": float,
                "jurisdiction": str,
                "prediction_datetime": str,
                "water_level_m": float,
                "data_type": str,
                "tide_type": str,
                "fetched_at": str,
            },
            pk="record_id",
        )
        db["tidal_readings"].create_index(["station_id"], if_not_exists=True)
        db["tidal_readings"].create_index(["prediction_datetime"], if_not_exists=True)

    if "salmon_escapement" not in db.table_names():
        db["salmon_escapement"].create(
            {
                "record_id": str,
                "population_id": str,
                "waterbody_name": str,
                "gazetted_name": str,
                "watershed_code": str,
                "species": str,
                "analysis_year": int,
                "max_estimate": int,
                "stream_lat": float,
                "stream_lng": float,
                "jurisdiction": str,
                "source": str,
                "ingested_at": str,
            },
            pk="record_id",
        )
        db["salmon_escapement"].create_index(["species"], if_not_exists=True)
        db["salmon_escapement"].create_index(["waterbody_name"], if_not_exists=True)

    if "sessions" not in db.table_names():
        db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                date        TEXT,
                date_approx TEXT,
                overall_notes TEXT,
                created_at  TEXT DEFAULT (datetime('now'))
            )
        """)

    if "stops" not in db.table_names():
        db.execute("""
            CREATE TABLE IF NOT EXISTS stops (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id          INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                location_text       TEXT NOT NULL,
                location_name       TEXT,
                lat                 REAL,
                lng                 REAL,
                ohn_segment_id      TEXT,
                location_method     TEXT,
                location_confidence REAL,
                species_caught      TEXT,
                party_species_caught TEXT,
                was_productive      INTEGER,
                technique           TEXT,
                gear                TEXT,
                water_level         TEXT,
                water_clarity       TEXT,
                water_temp_c        REAL,
                weather_notes       TEXT,
                notes               TEXT,
                time_of_day         TEXT,
                hour_of_day         INTEGER,
                photo_lat           REAL,
                photo_lng           REAL,
                photo_taken_at      TEXT,
                photo_url           TEXT,
                created_at          TEXT DEFAULT (datetime('now'))
            )
        """)

    if "catches" not in db.table_names():
        db.execute("""
            CREATE TABLE IF NOT EXISTS catches (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                stop_id             INTEGER NOT NULL REFERENCES stops(id) ON DELETE CASCADE,
                session_id          INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                user_id             INTEGER NOT NULL,
                species             TEXT NOT NULL,
                count               INTEGER,
                biggest_size        TEXT,
                biggest_size_cm     REAL,
                bait                TEXT,
                photo_path          TEXT,
                photo_url           TEXT,
                photo_lat           REAL,
                photo_lng           REAL,
                photo_taken_at      TEXT,
                caught_at           TEXT,
                created_at          TEXT DEFAULT (datetime('now'))
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_catches_stop ON catches(stop_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_catches_session ON catches(session_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_catches_user ON catches(user_id)")

    if "personal_bests" not in db.table_names():
        # One row per (user, species) — the current best confirmed-or-not
        # size on record, updated at catch-insert time by
        # trip_logger._maybe_update_personal_best whenever a structured
        # catch (from the multi-catch logging UI) carries a size. Distinct
        # from computing "best of all catches" on every /fishdex read: this
        # is the explicit, persisted fact, with an UNIQUE constraint so
        # ON CONFLICT upserts have a target index to hit.
        db.execute("""
            CREATE TABLE IF NOT EXISTS personal_bests (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id         INTEGER NOT NULL,
                species         TEXT NOT NULL,
                best_size_cm    REAL NOT NULL,
                catch_id        INTEGER NOT NULL REFERENCES catches(id) ON DELETE CASCADE,
                updated_at      TEXT DEFAULT (datetime('now')),
                UNIQUE(user_id, species)
            )
        """)

    if "parsed_trips" not in db.table_names():
        db["parsed_trips"].create(
            {
                "trip_id": int,
                "user_id": str,
                "logged_at": str,
                "trip_date": str,
                "location_description": str,
                "waterbody_name": str,
                "lat": float,
                "lng": float,
                "ogf_id": int,
                "distance_to_segment_m": float,
                "species_caught": str,  # JSON array
                "species_observed": str,  # JSON array
                "species_targeted": str,
                "water_level": str,
                "water_clarity": str,
                "water_temp_c": float,
                "weather": str,
                "flow_trend": str,
                "habitat_notes": str,
                "spot_type": str,
                "fish_count": int,
                "was_productive": int,  # 0/1/null
                "gear": str,
                "notes": str,
                "raw_text": str,
                "location_method": str,
                "location_confidence": float,
            },
            pk="trip_id",
        )
        db["parsed_trips"].create_index(["ogf_id"], if_not_exists=True)
        db["parsed_trips"].create_index(["trip_date"], if_not_exists=True)
    else:
        # Migrate: add location resolution columns if absent
        pt_cols = {c.name for c in db["parsed_trips"].columns}
        for col, col_type in [("location_method", "TEXT"), ("location_confidence", "REAL")]:
            if col not in pt_cols:
                try:
                    db.execute(f"ALTER TABLE parsed_trips ADD COLUMN {col} {col_type}")
                except Exception:
                    pass

    if "knowledge_sources" not in db.table_names():
        db["knowledge_sources"].create(
            {
                "id": int,
                "source_type": str,
                "source_id": str,
                "title": str,
                "url": str,
                "channel_name": str,
                "published_at": str,
                "search_query": str,
                "transcript_raw": str,
                "ingested_at": str,
            },
            pk="id",
        )
        db["knowledge_sources"].create_index(
            ["source_type", "source_id"], unique=True, if_not_exists=True
        )

    if "knowledge_chunks" not in db.table_names():
        db["knowledge_chunks"].create(
            {
                "id": int,
                "source_id": int,
                "chunk_index": int,
                "chunk_text": str,
                "created_at": str,
            },
            pk="id",
            foreign_keys=[("source_id", "knowledge_sources", "id")],
        )
        db["knowledge_chunks"].create_index(["source_id"], if_not_exists=True)
        db["knowledge_chunks"].enable_fts(["chunk_text"], create_triggers=True)

    db.execute("""
        CREATE TABLE IF NOT EXISTS api_usage (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id      TEXT,
            timestamp       TEXT DEFAULT (datetime('now')),
            model           TEXT,
            input_tokens    INTEGER,
            output_tokens   INTEGER,
            total_tokens    INTEGER,
            tool_calls_made INTEGER DEFAULT 0,
            endpoint        TEXT DEFAULT 'chat'
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS chat_sessions (
            session_id      TEXT PRIMARY KEY,
            started_at      TEXT DEFAULT (datetime('now')),
            ended_at        TEXT,
            turn_count      INTEGER DEFAULT 0,
            summary         TEXT
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id      TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
            role            TEXT NOT NULL,
            content         TEXT NOT NULL,
            turn_index      INTEGER NOT NULL,
            created_at      TEXT DEFAULT (datetime('now'))
        )
    """)

    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_session
            ON chat_messages(session_id)
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS angler_context (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL DEFAULT 1,
            content         TEXT NOT NULL DEFAULT '',
            last_updated    TEXT DEFAULT (datetime('now')),
            session_count   INTEGER DEFAULT 0
        )
    """)
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_angler_context_user
            ON angler_context(user_id)
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS segment_synthesis (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            cache_key       TEXT UNIQUE NOT NULL,
            user_id         INTEGER,
            lat             REAL,
            lng             REAL,
            location_name   TEXT,
            jurisdiction    TEXT,
            synthesis       TEXT NOT NULL,
            data_sources    TEXT,
            computed_at     TEXT DEFAULT (datetime('now')),
            hit_count       INTEGER DEFAULT 0
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_segment_synthesis_key
            ON segment_synthesis(cache_key)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_segment_synthesis_loc
            ON segment_synthesis(lat, lng)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS tool_usage (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id      TEXT,
            timestamp       TEXT DEFAULT (datetime('now')),
            tool_name       TEXT NOT NULL,
            input_summary   TEXT,
            success         INTEGER DEFAULT 1
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_tool_usage_session ON tool_usage(session_id)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_tool_usage_tool ON tool_usage(tool_name)
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS session_conditions (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id              INTEGER NOT NULL UNIQUE,
            enriched_at             TEXT DEFAULT (datetime('now')),
            enrichment_source       TEXT,

            air_temp_c              REAL,
            feels_like_c            REAL,
            pressure_hpa            REAL,
            precip_mm               REAL,
            cloud_cover_pct         INTEGER,
            wind_speed_kmh          REAL,
            wind_direction_deg      INTEGER,
            weather_code            INTEGER,

            water_temp_c            REAL,
            do_mgl                  REAL,
            ph                      REAL,
            conductivity_us_cm      REAL,
            turbidity_fnu           REAL,
            pwqmn_station_name      TEXT,
            pwqmn_station_dist_km   REAL,
            pwqmn_sampled_at        TEXT,

            water_temp_anomaly_c    REAL,
            air_temp_anomaly_c      REAL,
            anomaly_flag            TEXT,

            days_since_rain         INTEGER,
            moon_phase              REAL,
            season                  TEXT,
            time_of_day             TEXT,

            FOREIGN KEY (session_id) REFERENCES sessions(id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_session_conditions_session
            ON session_conditions(session_id)
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            username            TEXT UNIQUE NOT NULL,
            display_name        TEXT,
            created_at          TEXT DEFAULT (datetime('now')),
            last_seen_at        TEXT,
            is_active           INTEGER DEFAULT 1,
            daily_message_limit INTEGER DEFAULT 50,
            role                TEXT DEFAULT 'beta'
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS invite_codes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            code        TEXT UNIQUE NOT NULL,
            created_by  INTEGER,
            used_by     INTEGER,
            created_at  TEXT DEFAULT (datetime('now')),
            used_at     TEXT,
            is_active   INTEGER DEFAULT 1,
            note        TEXT
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS user_sessions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL,
            token       TEXT UNIQUE NOT NULL,
            created_at  TEXT DEFAULT (datetime('now')),
            expires_at  TEXT,
            last_used_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS daily_usage (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL,
            date            TEXT NOT NULL,
            message_count   INTEGER DEFAULT 0,
            UNIQUE(user_id, date)
        )
    """)

    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_user_sessions_token ON user_sessions(token)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_daily_usage_user_date ON daily_usage(user_id, date)
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS map_segments (
            ogf_id              INTEGER PRIMARY KEY,
            lat                 REAL NOT NULL,
            lng                 REAL NOT NULL,
            score_balanced      REAL,
            score_easy          REAL,
            score_adventure     REAL,
            habitat_score       REAL,
            access_score        REAL,
            stream_order        INTEGER,
            watercourse_name    TEXT,
            nearest_named_stream TEXT,
            is_confluence       INTEGER DEFAULT 0,
            connected_to_waterbody INTEGER DEFAULT 0,
            observation_pressure REAL,
            top1_species        TEXT,
            top1_prob           REAL,
            top2_species        TEXT,
            top2_prob           REAL,
            google_maps_url     TEXT,
            swoop_url           TEXT
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_map_segments_lat_lng
            ON map_segments(lat, lng)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_map_segments_score_balanced
            ON map_segments(score_balanced DESC)
    """)


def migrate_angler_context_multi_user(db: Database) -> None:
    """Convert singleton angler_context to per-user table. Idempotent."""
    if "angler_context" not in db.table_names():
        return
    cols = {c.name for c in db["angler_context"].columns}
    if "user_id" in cols:
        return  # Already migrated

    try:
        existing_row = db["angler_context"].get(1)
        existing_content = existing_row.get("content", "") if existing_row else ""
        existing_session_count = existing_row.get("session_count", 0) if existing_row else 0
        existing_last_updated = existing_row.get("last_updated") if existing_row else None
    except Exception:
        existing_content = ""
        existing_session_count = 0
        existing_last_updated = None

    db.execute("ALTER TABLE angler_context RENAME TO angler_context_old")
    db.execute("""
        CREATE TABLE angler_context (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id         INTEGER NOT NULL DEFAULT 1,
            content         TEXT NOT NULL DEFAULT '',
            last_updated    TEXT DEFAULT (datetime('now')),
            session_count   INTEGER DEFAULT 0
        )
    """)
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_angler_context_user
            ON angler_context(user_id)
    """)
    if existing_content:
        db.execute(
            "INSERT INTO angler_context (user_id, content, last_updated, session_count) "
            "VALUES (1, ?, ?, ?)",
            [
                existing_content,
                existing_last_updated or datetime.now().isoformat(),
                existing_session_count,
            ],
        )
    db.execute("DROP TABLE IF EXISTS angler_context_old")
    db.conn.commit()


def migrate_user_fields(db: Database) -> None:
    """Add user_id to personal tables. Idempotent. Existing rows get user_id=1."""
    personal_tables = [
        "sessions",
        "stops",
        "behavioral_insights",
        "session_conditions",
        "chat_sessions",
        "chat_messages",
        "api_usage",
        "tool_usage",
    ]
    for table in personal_tables:
        if table not in db.table_names():
            continue
        try:
            db.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER DEFAULT 1")
            if table in ("chat_sessions", "chat_messages", "api_usage", "tool_usage"):
                existing_rows = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if existing_rows:
                    logger.warning(
                        "%s: %d existing rows cannot be traced to a user and were left on user 1",
                        table,
                        existing_rows,
                    )
        except Exception:
            pass  # Column already exists
        try:
            db.execute(f"UPDATE {table} SET user_id = 1 WHERE user_id IS NULL")
            db.conn.commit()
        except Exception:
            pass

    # Ensure Jason is user_id=1
    try:
        existing = list(db.execute("SELECT id FROM users WHERE id = 1").fetchall())
        if not existing:
            db.execute(
                "INSERT OR IGNORE INTO users (id, username, display_name, role) "
                "VALUES (1, 'jason', 'Jason', 'admin')"
            )
            db.conn.commit()
    except Exception:
        pass


def migrate_trip_owners_and_shared_insights(db: Database) -> None:
    """Give `trips` an owner, and move seeded insights out of user 1's rows.

    `trips` and the legacy `parsed_trips` predate multi-user, so every row in them
    is the captain's: they are assigned to user 1 here, once, and a later write that
    forgets its user_id stays NULL and visible rather than silently becoming his.
    `shared_insights` holds what the seed commands load for everyone (the waterfowl
    dispersal notes). Those used to be written as user 1's own insights, so no other
    angler ever saw them and the captain could not tell them from his own.

    `recommendations` has no writer and no reader in the app, so it gets no owner;
    its storage module is retired and the empty table is left alone.
    """
    if "trips" in db.table_names():
        if "user_id" not in {c.name for c in db["trips"].columns}:
            db.execute("ALTER TABLE trips ADD COLUMN user_id INTEGER")
            db.execute("UPDATE trips SET user_id = 1")
        db.execute("CREATE INDEX IF NOT EXISTS idx_trips_user ON trips (user_id, date)")
    if "parsed_trips" in db.table_names():
        db.execute(
            "UPDATE parsed_trips SET user_id = '1' WHERE user_id IS NULL OR user_id = 'default'"
        )
    if "shared_insights" not in db.table_names():
        db["shared_insights"].create(
            {
                "id": int,
                "species": str,
                "condition_type": str,
                "condition_context": str,
                "conclusion": str,
                "confidence": str,
                "source_type": str,
                "source_detail": str,
                "evidence_count": int,
                "jurisdiction": str,
                "lat": float,
                "lng": float,
                "recommendation": str,
                "condition_season": str,
                "location_name": str,
                "last_validated": str,
                "created_at": str,
            },
            pk="id",
        )
        db["shared_insights"].create_index(["species"], if_not_exists=True)
    db.conn.commit()


def migrate_stream_segments_multi_jurisdiction(db: Database) -> None:
    """Add stream_order and segment_source columns to stream_segments. Idempotent.

    stream_order: Strahler order (NULL for existing OHN rows that predate this migration)
    segment_source: 'OHN' for Ontario Hydro Network, 'FWA' for BC Freshwater Atlas
    """
    if "stream_segments" not in db.table_names():
        return
    cols = {c.name for c in db["stream_segments"].columns}
    if "stream_order" not in cols:
        try:
            db.execute("ALTER TABLE stream_segments ADD COLUMN stream_order INTEGER")
        except Exception:
            pass
    if "segment_source" not in cols:
        try:
            db.execute("ALTER TABLE stream_segments ADD COLUMN segment_source TEXT DEFAULT 'OHN'")
            db.execute(
                "UPDATE stream_segments SET segment_source = 'OHN' WHERE segment_source IS NULL"
            )
            db.conn.commit()
        except Exception:
            pass


def migrate_observations_source(db: Database) -> None:
    """Add source column to observations table. Idempotent.

    Existing rows (all iNaturalist) receive source='iNaturalist'.
    """
    if "observations" not in db.table_names():
        return
    cols = {c.name for c in db["observations"].columns}
    if "source" not in cols:
        try:
            db.execute("ALTER TABLE observations ADD COLUMN source TEXT DEFAULT 'iNaturalist'")
            db.execute("UPDATE observations SET source = 'iNaturalist' WHERE source IS NULL")
            db.conn.commit()
        except Exception:
            pass


def migrate_observations_licensing(db: Database) -> None:
    """Add licence and attribution columns to observations. Idempotent.

    Existing rows are left NULL rather than defaulted: we genuinely do not know
    what licence they carry until they are backfilled from the cached API
    responses, and guessing would be worse than an honest gap.
    """
    if "observations" not in db.table_names():
        return
    cols = {c.name for c in db["observations"].columns}
    for name, coltype in (
        ("license_code", "TEXT"),
        ("photo_license_code", "TEXT"),
        ("observer_id", "INTEGER"),
        ("uri", "TEXT"),
    ):
        if name not in cols:
            try:
                db.execute(f"ALTER TABLE observations ADD COLUMN {name} {coltype}")
            except Exception:
                pass
    db.conn.commit()


def migrate_species_status_provenance(db: Database) -> None:
    """Add status provenance to species_ranges. Idempotent.

    Left NULL for every existing row on purpose: none of the statuses in the
    committed species file were checked against a registry, so none may claim
    to have been. NULL is what makes the SAR check fail closed.
    """
    if "species_ranges" not in db.table_names():
        return

    # `status_verified_at` was stamped on every run of verify-species-status,
    # including a no-op re-application of the same export. That is honest as
    # "when did we last check" and dishonest as "when was this verified" — the
    # date moved on runs where nothing was confirmed anew. Renaming the column
    # is the fix; the behaviour was right and the name was not. Rename first so
    # the add-missing loop below does not create an empty second column beside
    # the populated one and silently orphan every existing citation.
    cols = {c.name for c in db["species_ranges"].columns}
    if "status_verified_at" in cols and "status_last_checked_at" not in cols:
        try:
            db.execute(
                "ALTER TABLE species_ranges "
                "RENAME COLUMN status_verified_at TO status_last_checked_at"
            )
            db.conn.commit()
            cols = {c.name for c in db["species_ranges"].columns}
        except Exception:  # noqa: BLE001 - older SQLite lacks RENAME COLUMN
            logger.warning(
                "Could not rename status_verified_at; leaving it in place",
                exc_info=True,
            )

    for name in (
        "status_source",
        "status_source_url",
        "status_last_checked_at",
        "status_assessed_on",
    ):
        if name not in cols:
            try:
                db.execute(f"ALTER TABLE species_ranges ADD COLUMN {name} TEXT")
            except Exception:
                pass
    db.conn.commit()


def migrate_gbif_licensing(db: Database) -> None:
    """Add licence and attribution columns to gbif_observations. Idempotent.

    Left NULL for existing rows rather than defaulted — the licence is a fact
    about the publishing dataset, not something we may assume.
    """
    if "gbif_observations" not in db.table_names():
        return
    cols = {c.name for c in db["gbif_observations"].columns}
    for name, coltype in (
        ("license_code", "TEXT"),
        ("license_uri", "TEXT"),
        ("dataset_key", "TEXT"),
        ("rights_holder", "TEXT"),
        ("recorded_by", "TEXT"),
    ):
        if name not in cols:
            try:
                db.execute(f"ALTER TABLE gbif_observations ADD COLUMN {name} {coltype}")
            except Exception:
                pass
    db.conn.commit()


def migrate_observation_position_indexes(db: Database) -> None:
    """Index the position of observations and GBIF occurrences. Idempotent.

    Every "records near here" lookup is a lat/lng box. Without an index each one
    reads the whole table, and the map's `species=` filter makes one per spot.
    """
    for table in ("observations", "gbif_observations"):
        if table in db.table_names():
            db.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_position ON {table}(lat, lng)")
    db.conn.commit()


def migrate_ingest_runs(db: Database) -> None:
    """Create the durable ledger for individual ingest source runs."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS ingest_runs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            source              TEXT NOT NULL,
            jurisdiction        TEXT,
            area                TEXT,
            started_at          TEXT NOT NULL,
            finished_at         TEXT,
            fetched             INTEGER NOT NULL DEFAULT 0,
            stored              INTEGER NOT NULL DEFAULT 0,
            skipped             INTEGER NOT NULL DEFAULT 0,
            empty_count         INTEGER NOT NULL DEFAULT 0,
            empty_share         REAL NOT NULL DEFAULT 0,
            status              TEXT NOT NULL,
            error               TEXT
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ingest_runs_started ON ingest_runs(started_at DESC)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ingest_runs_source ON ingest_runs(source, jurisdiction)"
    )
    db.conn.commit()


def migrate_gbif_survey_provenance(db: Database) -> None:
    """Add survey-provenance columns to gbif_observations. Idempotent.

    These fields arrive from GBIF on gear-based records (electrofishing, seine,
    fyke net) and were previously discarded at parse, so a standardised survey
    record was stored indistinguishably from a casual photo. Left NULL for
    existing rows: absent is not the same as "no gear was used", and inventing
    a value here would be inventing the survey.

    Re-ingesting backfills them for records the adapter sees again.
    """
    if "gbif_observations" not in db.table_names():
        return
    cols = {c.name for c in db["gbif_observations"].columns}
    for name, coltype in (
        ("sampling_protocol", "TEXT"),
        ("event_id", "TEXT"),
        ("sampling_effort", "TEXT"),
        ("sample_size_value", "REAL"),
        ("sample_size_unit", "TEXT"),
    ):
        if name not in cols:
            try:
                db.execute(f"ALTER TABLE gbif_observations ADD COLUMN {name} {coltype}")
            except Exception:
                pass
    db.conn.commit()


def migrate_regulation_chunks_zone_name(db: Database) -> None:
    """Add zone_name column to regulation_chunks for human-readable region names.

    Idempotent. BC uses region names ("Vancouver Island"), QC uses zone names.
    The existing zone INTEGER column remains the PK component; zone_name is metadata.
    """
    if "regulation_chunks" not in db.table_names():
        return
    cols = {c.name for c in db["regulation_chunks"].columns}
    if "zone_name" not in cols:
        try:
            db.execute("ALTER TABLE regulation_chunks ADD COLUMN zone_name TEXT")
            db.conn.commit()
        except Exception:
            pass


def migrate_segment_synthesis_jurisdiction(db: Database) -> None:
    """Add jurisdiction column to segment_synthesis for cross-jurisdiction cache
    collision safety — see src/services/synthesis_cache.py. Idempotent.
    """
    if "segment_synthesis" not in db.table_names():
        return
    cols = {c.name for c in db["segment_synthesis"].columns}
    if "jurisdiction" not in cols:
        try:
            db.execute("ALTER TABLE segment_synthesis ADD COLUMN jurisdiction TEXT")
            db.conn.commit()
        except Exception:
            pass


def migrate_segment_synthesis_user(db: Database) -> None:
    """Add user_id to segment_synthesis so one angler's reply is never served
    to another — see src/services/synthesis_cache.py. Idempotent.

    Rows written before this column existed have user_id NULL. Lookups filter
    on `user_id = ?`, so a NULL row matches nobody: we cannot tell whose
    catches and visits it was built from, so it is never served. It is inert
    and gets replaced as each user asks again.
    """
    if "segment_synthesis" not in db.table_names():
        return
    cols = {c.name for c in db["segment_synthesis"].columns}
    if "user_id" not in cols:
        try:
            db.execute("ALTER TABLE segment_synthesis ADD COLUMN user_id INTEGER")
            db.conn.commit()
        except Exception:
            pass


def migrate_dismissed_segments_user(db: Database) -> dict[str, int] | None:
    """Make dismissed_segments per-user (primary key becomes user_id + ogf_id). Idempotent.

    The old table had `ogf_id` as its only key, so one angler's blank stop hid
    that water from everyone's Explore. SQLite cannot change a primary key in
    place, so the table is rebuilt, in one transaction so an interruption
    cannot leave the old rows orphaned.

    Existing rows have no recorded owner. A dismissal is a soft ranking
    signal, and keeping it under the wrong owner is the leak being fixed, so:

    - `unproductive_trip_log` rows are traced to every user with a blank stop
      on that segment, one row per such user.
    - Anything untraced (dismiss-tool rows, log rows with no matching stop)
      goes to the only user when there is exactly one, and is dropped otherwise.

    Returns the traced/assigned/dropped counts, or None if nothing was migrated.
    """
    if "dismissed_segments" not in db.table_names():
        return None
    cols = {c.name for c in db["dismissed_segments"].columns}
    if "user_id" in cols:
        return None

    tables = set(db.table_names())
    users = (
        [r[0] for r in db.execute("SELECT id FROM users LIMIT 2").fetchall()]
        if "users" in tables
        else []
    )
    sole_user = users[0] if len(users) == 1 else None

    with db.conn:
        db.execute("BEGIN")
        db.execute("ALTER TABLE dismissed_segments RENAME TO dismissed_segments_old")
        db.execute(
            "CREATE TABLE dismissed_segments ("
            "user_id INTEGER, ogf_id INTEGER, dismissed_at TEXT, reason TEXT, "
            "PRIMARY KEY (user_id, ogf_id))"
        )
        traced = 0
        if "stops" in tables:
            traced = db.execute(
                "INSERT OR IGNORE INTO dismissed_segments "
                "(user_id, ogf_id, dismissed_at, reason) "
                "SELECT DISTINCT st.user_id, o.ogf_id, o.dismissed_at, o.reason "
                "FROM dismissed_segments_old o "
                "JOIN stops st ON CAST(st.ohn_segment_id AS INTEGER) = o.ogf_id "
                "WHERE o.reason = 'unproductive_trip_log' "
                "AND COALESCE(st.was_productive, 0) = 0 "
                "AND st.user_id IS NOT NULL"
            ).rowcount
        untraced = (
            "FROM dismissed_segments_old "
            "WHERE ogf_id NOT IN (SELECT ogf_id FROM dismissed_segments)"
        )
        assigned = dropped = 0
        if sole_user is not None:
            assigned = db.execute(
                "INSERT INTO dismissed_segments (user_id, ogf_id, dismissed_at, reason) "
                f"SELECT ?, ogf_id, dismissed_at, reason {untraced}",
                [sole_user],
            ).rowcount
        else:
            dropped = db.execute(f"SELECT COUNT(*) {untraced}").fetchone()[0]
        db.execute("DROP TABLE dismissed_segments_old")

    counts = {"traced": traced, "assigned": assigned, "dropped": dropped}
    log = logger.warning if dropped else logger.info
    log(
        "dismissed_segments made per-user: %d traced to their owner, "
        "%d assigned to the only user, %d dropped (owner unknown)",
        traced,
        assigned,
        dropped,
    )
    return counts


def cleanup_old_gauge_readings(db: Database, days: int = 7) -> None:
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    db.execute("DELETE FROM stream_gauge_readings WHERE reading_datetime < ?", [cutoff])


def _ensure_llm_usage(db: Database) -> None:
    from src.llm.ledger import create_table

    create_table(db)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[Database], None]


def migrate_user_home(db: Database) -> None:
    """Give each user a home point and jurisdiction, and seed user 1's from the profile file.

    Home used to live only in data/user_profile.json, so every user's place names
    were ranked by distance from the captain's home. Idempotent. The profile file is
    read only when it exists: a missing file seeds nothing, so user 1 keeps the
    legacy fallback instead of being given a home nobody chose. A home already
    stored is never overwritten.
    """
    if "users" not in db.table_names():
        return
    cols = {c.name for c in db["users"].columns}
    for col, decl in (
        ("home_name", "TEXT"),
        ("home_lat", "REAL"),
        ("home_lng", "REAL"),
        ("home_jurisdiction", "TEXT"),
    ):
        if col not in cols:
            db.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
    db.conn.commit()

    from src.storage.profile import PROFILE_PATH, read_profile_file

    profile = read_profile_file(PROFILE_PATH)
    if profile is None:
        return
    home = profile.home_location
    db.execute(
        "UPDATE users SET home_name = ?, home_lat = ?, home_lng = ?, home_jurisdiction = ? "
        "WHERE id = 1 AND home_lat IS NULL AND home_lng IS NULL",
        [
            home.name if home else None,
            home.lat if home else None,
            home.lng if home else None,
            profile.home_jurisdiction,
        ],
    )
    db.conn.commit()


def migrate_questionnaire_answers(db: Database) -> None:
    """Create the onboarding answers table. Idempotent. Nothing is backfilled: accounts
    made before the questionnaire have no answers and are not asked retroactively."""
    from src.storage.questionnaire import ensure_tables

    ensure_tables(db)


def migrate_questionnaire_presented_order(db: Database) -> None:
    """Add the column that records the left-right order a this-or-that pair was shown in.
    Idempotent. Existing answers keep NULL: their order was never recorded and is not guessed."""
    from src.storage.questionnaire import ensure_tables

    ensure_tables(db)


# The schema's history, in the order it must run. Numbers are permanent: a step
# that has run on any database is never edited or renumbered, and a change goes in
# as a new step at the end. Version 1 is everything the app created before
# migrations were numbered; every step is idempotent, so a database that predates
# this table simply runs them all once and records that it did.


def _stream_segment_spatial_from_wkt(geom_wkt: str | None) -> dict:
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    pairs = re.findall(rf"(?:\(|,)\s*({number})\s+({number})", geom_wkt or "")
    if not pairs:
        return dict.fromkeys(
            ("min_lon", "max_lon", "min_lat", "max_lat", "centroid_lat", "centroid_lng")
        )
    lngs, lats = zip(*((float(lng), float(lat)) for lng, lat in pairs))
    return {
        "min_lon": min(lngs),
        "max_lon": max(lngs),
        "min_lat": min(lats),
        "max_lat": max(lats),
        "centroid_lat": sum(lats) / len(lats),
        "centroid_lng": sum(lngs) / len(lngs),
    }


def _stream_segment_spatial(row) -> dict | None:
    """Derive bbox and centroid for a stream_segments row from its WKT/centroid."""
    if isinstance(row, dict):

        def _get(k):
            return row.get(k)
    else:

        def _get(k):
            try:
                return row[k]
            except Exception:
                return None

    spatial = _stream_segment_spatial_from_wkt(_get("geom_wkt"))
    if spatial["centroid_lat"] is not None:
        return spatial
    clat, clng = _get("centroid_lat"), _get("centroid_lng")
    if clat is not None and clng is not None:
        try:
            clat_f, clng_f = float(clat), float(clng)
            return {
                "min_lon": clng_f,
                "max_lon": clng_f,
                "min_lat": clat_f,
                "max_lat": clat_f,
                "centroid_lat": clat_f,
                "centroid_lng": clng_f,
            }
        except Exception:
            return None
    return None


def _ensure_stream_segments_rtree(db: Database) -> None:
    """Create the stream_segments R*Tree companion and sync triggers. Idempotent."""
    if "stream_segments" not in db.table_names():
        return
    # hydro_segments is a separate graph table keyed to its own rowids.
    db.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS stream_segments_rtree "
        "USING rtree(id, min_lon, max_lon, min_lat, max_lat)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_stream_segments_missing_spatial "
        "ON stream_segments(min_lat, min_lon) WHERE min_lat IS NULL OR min_lon IS NULL"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_stream_segments_lower_name ON stream_segments(LOWER(name))"
    )
    db.execute(
        """
        CREATE TRIGGER IF NOT EXISTS stream_segments_rtree_ai
        AFTER INSERT ON stream_segments BEGIN
            INSERT OR REPLACE INTO stream_segments_rtree(id, min_lon, max_lon, min_lat, max_lat)
            VALUES (new.rowid, COALESCE(new.min_lon, new.centroid_lng),
                    COALESCE(new.max_lon, new.centroid_lng),
                    COALESCE(new.min_lat, new.centroid_lat),
                    COALESCE(new.max_lat, new.centroid_lat));
        END
        """
    )
    db.execute(
        """
        CREATE TRIGGER IF NOT EXISTS stream_segments_rtree_au
        AFTER UPDATE OF min_lon, max_lon, min_lat, max_lat, centroid_lat, centroid_lng
        ON stream_segments BEGIN
            DELETE FROM stream_segments_rtree WHERE id = old.rowid;
            INSERT INTO stream_segments_rtree(id, min_lon, max_lon, min_lat, max_lat)
            VALUES (new.rowid, COALESCE(new.min_lon, new.centroid_lng),
                    COALESCE(new.max_lon, new.centroid_lng),
                    COALESCE(new.min_lat, new.centroid_lat),
                    COALESCE(new.max_lat, new.centroid_lat));
        END
        """
    )
    db.execute(
        """
        CREATE TRIGGER IF NOT EXISTS stream_segments_rtree_ad
        AFTER DELETE ON stream_segments BEGIN
            DELETE FROM stream_segments_rtree WHERE id = old.rowid;
        END
        """
    )


def migrate_stream_segments_spatial_index(db: Database) -> None:
    """Add bbox/centroid columns and R*Tree to stream_segments and backfill. Idempotent."""
    if "stream_segments" not in db.table_names():
        return
    cols = {c.name for c in db["stream_segments"].columns}
    for col, decl in [
        ("min_lon", "REAL"),
        ("max_lon", "REAL"),
        ("min_lat", "REAL"),
        ("max_lat", "REAL"),
        ("centroid_lat", "REAL"),
        ("centroid_lng", "REAL"),
    ]:
        if col not in cols:
            try:
                db.execute(f"ALTER TABLE stream_segments ADD COLUMN {col} {decl}")
            except Exception:
                pass
    cols = {c.name for c in db["stream_segments"].columns}
    needed = {"min_lon", "max_lon", "min_lat", "max_lat", "centroid_lat", "centroid_lng"}
    if needed.issubset(cols):
        rows = list(
            db.execute(
                "SELECT rowid, ogf_id, geom_wkt, centroid_lat, centroid_lng, "
                "min_lon, min_lat, max_lon, max_lat "
                "FROM stream_segments"
            ).fetchall()
        )
        updates = []
        for _rowid, ogf_id, geom_wkt, clat, clng, min_lon, min_lat, max_lon, max_lat in rows:
            if None not in (min_lon, min_lat, max_lon, max_lat, clat, clng):
                continue
            sp = _stream_segment_spatial(
                {"geom_wkt": geom_wkt, "centroid_lat": clat, "centroid_lng": clng}
            )
            if not sp:
                continue
            updates.append(
                (
                    sp["min_lon"],
                    sp["max_lon"],
                    sp["min_lat"],
                    sp["max_lat"],
                    sp["centroid_lat"],
                    sp["centroid_lng"],
                    ogf_id,
                )
            )
        if updates:
            db.conn.executemany(
                "UPDATE stream_segments SET min_lon=?, max_lon=?, min_lat=?, max_lat=?, "
                "centroid_lat=?, centroid_lng=? WHERE ogf_id=?",
                updates,
            )
            db.conn.commit()
    _ensure_stream_segments_rtree(db)
    db.execute("SAVEPOINT rebuild_stream_segments_rtree")
    try:
        db.execute("DELETE FROM stream_segments_rtree")
        db.execute(
            "INSERT INTO stream_segments_rtree(id, min_lon, max_lon, min_lat, max_lat) "
            "SELECT rowid, COALESCE(min_lon, centroid_lng), COALESCE(max_lon, centroid_lng), "
            "COALESCE(min_lat, centroid_lat), COALESCE(max_lat, centroid_lat) "
            "FROM stream_segments "
            "WHERE (min_lon IS NOT NULL OR centroid_lng IS NOT NULL) "
            "  AND (min_lat IS NOT NULL OR centroid_lat IS NOT NULL)"
        )
        db.execute("RELEASE SAVEPOINT rebuild_stream_segments_rtree")
    except Exception:
        db.execute("ROLLBACK TO SAVEPOINT rebuild_stream_segments_rtree")
        db.execute("RELEASE SAVEPOINT rebuild_stream_segments_rtree")
        raise


def migrate_hash_session_tokens(db: Database) -> None:
    """Migration 34: store sha256(token) instead of the token in user_sessions.

    Rewrites plaintext rows in place; rows already shaped like a hash are left alone, so
    it is safe to re-run. get_user_from_token still accepts a plaintext row that an older
    server wrote mid-deploy, and upgrades it on first use.
    """
    import hashlib

    from src.auth.auth import is_hashed_token

    if "user_sessions" not in db.table_names():
        return
    for row in db.execute("SELECT id, token FROM user_sessions").fetchall():
        if is_hashed_token(row[1]):
            continue
        db.execute(
            "UPDATE user_sessions SET token = ? WHERE id = ?",
            [hashlib.sha256(row[1].encode()).hexdigest(), row[0]],
        )


def migrate_exposures(db: Database) -> None:
    """Create the append-only record of places shown to each signed-in user."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS exposures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            item_ids TEXT NOT NULL,
            ranks TEXT NOT NULL,
            shown_at TEXT NOT NULL DEFAULT (datetime('now')),
            request_id TEXT
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_exposures_user_shown ON exposures(user_id, shown_at)"
    )
    db.conn.commit()


def migrate_feedback(db: Database) -> None:
    """Store private beta feedback, unread until reviewed by the operator."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            text TEXT NOT NULL,
            page TEXT NOT NULL,
            request_id TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            read_at TEXT
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_feedback_user ON feedback(user_id)")
    db.conn.commit()


def migrate_sessions_reflection(db: Database) -> None:
    """Add the column that holds a trip's reflection text. Idempotent.

    NULL means no reflection was stored: the model call failed, the trip
    predates the feature, or it was logged by a path that does not reflect.
    Nothing is backfilled; a reflection is written once, when the trip is logged.
    """
    if "sessions" not in db.table_names():
        return
    if "reflection" not in {c.name for c in db["sessions"].columns}:
        db.execute("ALTER TABLE sessions ADD COLUMN reflection TEXT")
    db.conn.commit()


def migrate_photo_import(db: Database) -> None:
    """Create the photo-import batch and item tables and the columns that mark history.

    Idempotent. Nothing is backfilled: every existing session is an ordinary trip
    (sessions.origin NULL). There are deliberately no foreign keys or CHECK
    constraints here: owner scoping is by user_id on every row, and a cascade
    between two anglers' rows must never be possible.
    """
    db.execute("""
        CREATE TABLE IF NOT EXISTS photo_import_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'open',
            processing_mode TEXT NOT NULL DEFAULT 'manual',
            use_location INTEGER NOT NULL DEFAULT 0,
            consent_version TEXT NOT NULL DEFAULT '',
            jurisdiction TEXT,
            session_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            finished_at TEXT
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS photo_import_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'review',
            sha256 TEXT,
            photo_path TEXT,
            photo_url TEXT,
            taken_at TEXT,
            taken_date TEXT,
            utc_offset TEXT,
            lat REAL,
            lng REAL,
            suggestion_state TEXT NOT NULL DEFAULT 'manual',
            shows_fish INTEGER,
            suggestion TEXT,
            duplicate_of INTEGER,
            catch_id INTEGER,
            error TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_import_items_batch ON photo_import_items(batch_id)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_import_items_user_sha "
        "ON photo_import_items(user_id, sha256)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_import_batches_user ON photo_import_batches(user_id)"
    )
    if "sessions" in db.table_names() and "origin" not in {c.name for c in db["sessions"].columns}:
        db.execute("ALTER TABLE sessions ADD COLUMN origin TEXT")
    if "catches" in db.table_names():
        have = {c.name for c in db["catches"].columns}
        for name in ("capture_date", "date_precision", "import_item_id"):
            if name not in have:
                db.execute(
                    f"ALTER TABLE catches ADD COLUMN {name} "
                    f"{'INTEGER' if name == 'import_item_id' else 'TEXT'}"
                )
    db.conn.commit()


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "baseline_schema", _create_baseline_schema),
    Migration(2, "catches_species_confirmation", migrate_catches_species_confirmation),
    Migration(3, "catches_biggest_size_cm", migrate_catches_biggest_size_cm),
    Migration(4, "catches_caught_at", migrate_catches_caught_at),
    Migration(5, "behavioral_insights", migrate_behavioral_insights),
    Migration(6, "stops", migrate_stops),
    Migration(7, "angler_context_multi_user", migrate_angler_context_multi_user),
    # Adds user_id to the personal tables and backfills NULLs to user 1. This is the
    # backfill that used to run on every request; as a one-time step it assigns the
    # rows that predate multi-user and then stops, so a later write that forgets its
    # user_id stays NULL and visible instead of silently becoming the captain's.
    Migration(8, "user_fields", migrate_user_fields),
    Migration(9, "stream_segments_multi_jurisdiction", migrate_stream_segments_multi_jurisdiction),
    Migration(10, "observations_source", migrate_observations_source),
    Migration(11, "observations_licensing", migrate_observations_licensing),
    Migration(12, "gbif_licensing", migrate_gbif_licensing),
    Migration(13, "gbif_survey_provenance", migrate_gbif_survey_provenance),
    Migration(14, "observation_position_indexes", migrate_observation_position_indexes),
    Migration(15, "fish_surveys", _ensure_fish_surveys),
    Migration(16, "fishing_stretches", _ensure_fishing_stretches),
    Migration(17, "species_status_provenance", migrate_species_status_provenance),
    Migration(18, "regulation_chunks_zone_name", migrate_regulation_chunks_zone_name),
    Migration(19, "segment_synthesis_jurisdiction", migrate_segment_synthesis_jurisdiction),
    Migration(20, "segment_synthesis_user", migrate_segment_synthesis_user),
    Migration(21, "dismissed_segments_user", migrate_dismissed_segments_user),
    Migration(22, "user_patterns", migrate_user_patterns),
    Migration(23, "pins", migrate_pins),
    Migration(24, "weed_reports", migrate_weed_reports),
    Migration(25, "session_conditions_gauge", migrate_session_conditions_gauge),
    Migration(26, "species_images", migrate_species_images),
    Migration(27, "hydro_segments", _ensure_hydro_segments),
    Migration(28, "llm_usage", _ensure_llm_usage),
    Migration(29, "ingest_runs", migrate_ingest_runs),
    Migration(30, "stream_segments_spatial_index", migrate_stream_segments_spatial_index),
    Migration(31, "user_home", migrate_user_home),
    Migration(32, "trip_owners_and_shared_insights", migrate_trip_owners_and_shared_insights),
    Migration(33, "questionnaire_answers", migrate_questionnaire_answers),
    Migration(34, "hash_session_tokens", migrate_hash_session_tokens),
    Migration(35, "exposures", migrate_exposures),
    Migration(36, "feedback", migrate_feedback),
    Migration(37, "sessions_reflection", migrate_sessions_reflection),
    Migration(38, "questionnaire_presented_order", migrate_questionnaire_presented_order),
    Migration(39, "photo_import", migrate_photo_import),
)

assert [m.version for m in MIGRATIONS] == list(range(1, len(MIGRATIONS) + 1))


def applied_migrations(db: Database) -> set[int]:
    """Versions recorded as done. Empty for a database that has never been migrated."""
    if "schema_migrations" not in db.table_names():
        return set()
    return {r[0] for r in db.execute("SELECT version FROM schema_migrations").fetchall()}


def pending_migrations(db: Database) -> list[Migration]:
    done = applied_migrations(db)
    return [m for m in MIGRATIONS if m.version not in done]


def migrate(db: Database) -> list[Migration]:
    """Run every migration this database has not recorded, in order. Returns those it ran.

    The only place the schema changes. Call it once per process start (the API's
    lifespan, the CLI) or from `fishbot migrate`, never per request. When nothing
    is pending it only reads, so a caller that is not sure can call it safely.

    Foreign keys are off while it runs: SQLite's rebuild-a-table recipe (rename,
    create, copy, drop) needs that, and with them on a rename rewrites the
    foreign keys of every table that points at the one being rebuilt. They go back
    on afterwards, and a violation found then is logged, not hidden.
    """
    done = applied_migrations(db)
    unknown = sorted(done - {m.version for m in MIGRATIONS})
    if unknown:
        logger.warning(
            "database records migrations this code does not know (%s): it was migrated "
            "by newer code, so this code may not match its schema",
            ", ".join(map(str, unknown)),
        )
    pending = [m for m in MIGRATIONS if m.version not in done]
    if not pending:
        return []

    db.conn.commit()  # PRAGMA foreign_keys is a no-op inside a transaction
    foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
    db.execute("PRAGMA foreign_keys = OFF")
    ran: list[Migration] = []
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        for m in pending:
            logger.info("applying migration %d %s", m.version, m.name)
            m.apply(db)
            # Recorded only once the step has finished. A step cut short is re-run
            # from the top next time, which is safe because every step is idempotent.
            db.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at) "
                "VALUES (?, ?, ?)",
                [m.version, m.name, datetime.now().isoformat(timespec="seconds")],
            )
            db.conn.commit()
            ran.append(m)
    finally:
        if foreign_keys:
            db.execute("PRAGMA foreign_keys = ON")

    violations = db.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        logger.warning(
            "%d foreign key violation(s) after migrating (first: %s)",
            len(violations),
            violations[0],
        )
    return ran


def ensure_schema(db: Database) -> None:
    """Bring `db` up to the current schema; a read-only check when it already is.

    Kept for scripts and tests that open a Database themselves. Request paths
    do not call it: `get_db()` deliberately does not migrate.
    """
    migrate(db)
