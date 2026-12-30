"""Entry point for the fishbot CLI."""

from datetime import date as date_type
from pathlib import Path

import truststore
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.agent.chat import run_chat
from src.models.catch import Catch
from src.models.profile import Location, UserProfile
from src.models.trip import Trip
from src.storage.database import get_db
from src.storage.profile import get_user_home, load_profile, save_profile, set_user_home
from src.storage.trips import insert_trip, recent_trips

# Verify TLS against the OS trust store rather than certifi's bundle. A machine
# running TLS-inspecting software — a corporate proxy, or consumer antivirus
# such as Norton Web Shield — re-signs HTTPS with a private root that lives in
# the OS store and is not, and should not be, in certifi. Without this every
# network adapter fails with CERTIFICATE_VERIFY_FAILED while curl and git work
# fine, which reads as a dead API rather than a local trust problem.
#
# Verification is preserved; only the set of trusted roots changes. It patches
# SSLContext creation, so running it here — after the imports, before any
# client is constructed — is early enough.
truststore.inject_into_ssl()

app = typer.Typer(name="fishbot", help="Personal fishing exploration bot.")
console = Console()


@app.callback()
def _cli(
    ctx: typer.Context,
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show INFO-level detail from adapters."
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Errors only."),
) -> None:
    """Configure logging before any command runs.

    Nothing here ever called logging.basicConfig, so the root logger kept its
    default handler-less state and every logger.warning/error in the adapters
    went nowhere. Three separate silent failures this session traced back to
    it: PWQMN matching zero resources, the FMZ layer parsing every zone to
    None, and the diagnostics added to catch those. Warnings are visible by
    default now — a source that fails should say so without being asked.
    """
    import logging
    import os
    import sys

    from rich.logging import RichHandler

    if quiet:
        level = logging.ERROR
    elif verbose:
        level = logging.INFO
    else:
        # LOG_LEVEL has been in .env.example all along; it was simply never read.
        level = getattr(logging, os.environ.get("LOG_LEVEL", "WARNING").upper(), logging.WARNING)

    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True, show_path=False)],
        force=True,  # replace anything a library configured on import
    )
    # httpx logs every request at INFO; too noisy even in verbose mode.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    # `get_db()` no longer migrates, so a command opening a fresh or older database
    # would hit a missing table. Bring it current once, here; when it already is,
    # this is a read. `migrate` does its own, loudly, and `--help` touches nothing.
    # `import-shared` requires an initialized target and must never migrate users.
    # `export-users` reads the existing schema without modifying its source.
    if (
        ctx.invoked_subcommand
        not in (None, "migrate", "import-shared", "beta-status", "export-users")
        and not ctx.resilient_parsing
    ):
        if "--help" not in sys.argv:
            from src.storage.database import migrate as run_migrations

            run_migrations(get_db())


@app.command()
def migrate() -> None:
    """Bring the database schema up to date (run at deploy; safe to repeat)."""
    from src.storage.database import MIGRATIONS, get_db
    from src.storage.database import migrate as run_migrations

    db = get_db()
    applied = run_migrations(db)
    for m in applied:
        console.print(f"applied {m.version:>3}  {m.name}")
    console.print(
        f"[green]schema current[/green]: {len(applied)} applied, "
        f"{len(MIGRATIONS) - len(applied)} already in place."
    )


_USER_OPTION = typer.Option(
    None,
    "--user",
    "-u",
    envvar="FISHBOT_USER",
    help="Whose data this is (username). Required when the database has more than one user.",
)


def _cli_user_id(db, username: str | None) -> int:
    """Which user a command acts for. Never guessed when more than one could be meant.

    A named user must exist. With no name, the only user in the database is
    unambiguous; with several, writing under the wrong one is how a second
    angler's data lands in someone else's account, so the command stops and asks.
    """
    if "users" not in db.table_names():
        console.print("[red]No users yet. Run `fishbot serve` once to create the database.[/red]")
        raise typer.Exit(1)
    if username:
        row = db.execute(
            "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", [username]
        ).fetchone()
        if row is None:
            console.print(f"[red]No user named '{username}'.[/red]")
            raise typer.Exit(1)
        return row[0]
    rows = db.execute("SELECT id, username FROM users ORDER BY id").fetchall()
    if len(rows) == 1:
        return rows[0][0]
    names = ", ".join(r[1] for r in rows) or "none"
    console.print(
        f"[red]Which user? Pass --user <username> (or set FISHBOT_USER). Users here: {names}.[/red]"
    )
    raise typer.Exit(1)


def _home_profile(db, user_id: int) -> UserProfile:
    stored = get_user_home(db, user_id)
    if stored is None:
        # data/user_profile.json is user 1's file; nobody else inherits it.
        if user_id == 1:
            return load_profile()
        return UserProfile(home_jurisdiction="CA-ON")
    home, jurisdiction = stored
    return UserProfile(home_location=home, home_jurisdiction=jurisdiction or "CA-ON")


@app.command("import-shared")
def import_shared_command(source: str = typer.Argument(..., help="Seed database file")) -> None:
    """Replace corpus and map tables only; preserve all personal data."""
    import sqlite3
    from pathlib import Path

    from src.storage.database import DB_PATH
    from src.storage.ownership import import_shared

    try:
        import_shared(Path(source), DB_PATH, report=console.print)
    except (OSError, ValueError, sqlite3.Error) as exc:
        console.print(f"[red]Import failed; transaction rolled back:[/red] {exc}")
        raise typer.Exit(1) from exc


@app.command()
def run(user: str | None = _USER_OPTION) -> None:
    """Start the fishing bot chat."""
    run_chat(user_id=_cli_user_id(get_db(), user))


@app.command()
def serve(
    host: str = typer.Option("0.0.0.0", "--host", help="Bind address"),
    port: int = typer.Option(8000, "--port", "-p", help="Port to listen on"),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload (dev only)"),
) -> None:
    """Start the FishBot API server."""
    import os

    import uvicorn

    # Lets the app warn when it is reachable beyond this machine without a CORS list.
    os.environ["FISHBOT_BIND_HOST"] = host
    uvicorn.run("src.api.main:app", host=host, port=port, reload=reload)


@app.command()
def log(user: str | None = _USER_OPTION) -> None:
    """Interactively log a fishing trip."""
    db = get_db()
    user_id = _cli_user_id(db, user)
    profile = _home_profile(db, user_id)
    today = date_type.today().isoformat()

    trip_date_str = typer.prompt("Date (YYYY-MM-DD)", default=today)
    location_name = typer.prompt("Location name (lake/river)")
    jurisdiction = typer.prompt(
        "Jurisdiction (ISO 3166-2, e.g. CA-ON)",
        default=profile.home_jurisdiction,
    )
    lat_raw = typer.prompt("Latitude (blank to skip)", default="", show_default=False)
    lng_raw = typer.prompt("Longitude (blank to skip)", default="", show_default=False)

    catches: list[Catch] = []
    if typer.confirm("Any catches?", default=False):
        while True:
            species = typer.prompt("  Species (blank to stop)", default="", show_default=False)
            if not species:
                break
            length_raw = typer.prompt("  Length cm (blank to skip)", default="", show_default=False)
            weight_raw = typer.prompt("  Weight kg (blank to skip)", default="", show_default=False)
            released = typer.confirm("  Released?", default=True)
            catches.append(
                Catch(
                    species=species,
                    length_cm=float(length_raw) if length_raw else None,
                    weight_kg=float(weight_raw) if weight_raw else None,
                    released=released,
                )
            )

    gear_used_raw = typer.prompt("Gear used (comma-separated)", default="", show_default=False)
    conditions_notes = typer.prompt("Conditions (free text)", default="", show_default=False)
    what_worked = typer.prompt("What worked", default="", show_default=False)
    what_didnt = typer.prompt("What didn't", default="", show_default=False)
    notes = typer.prompt("General notes", default="", show_default=False)

    trip = Trip(
        date=date_type.fromisoformat(trip_date_str),
        jurisdiction=jurisdiction,
        location_name=location_name,
        lat=float(lat_raw) if lat_raw else None,
        lng=float(lng_raw) if lng_raw else None,
        species_caught=catches,
        gear_used=[g.strip() for g in gear_used_raw.split(",") if g.strip()],
        conditions={"notes": conditions_notes} if conditions_notes else {},
        notes=notes,
        what_worked=what_worked,
        what_didnt=what_didnt,
    )

    trip_id = insert_trip(db, trip, user_id=user_id)
    console.print(f"[green]Saved trip #{trip_id}[/green] — {location_name} on {trip_date_str}")


@app.command()
def recent(
    limit: int = typer.Option(10, "--limit", "-n", help="How many trips to show"),
    user: str | None = _USER_OPTION,
) -> None:
    """Show recent trips."""
    db = get_db()
    trips = recent_trips(db, user_id=_cli_user_id(db, user), limit=limit)
    if not trips:
        console.print("[dim]No trips logged yet. Run `fishbot log` to record one.[/dim]")
        return

    table = Table(title=f"Recent trips ({len(trips)})")
    table.add_column("Date")
    table.add_column("Location")
    table.add_column("Jurisdiction")
    table.add_column("Caught")
    table.add_column("Notes", overflow="fold")
    for t in trips:
        species = ", ".join(c.species for c in t.species_caught) if t.species_caught else "skunked"
        notes_bits = [t.what_worked, t.what_didnt, t.notes]
        notes_combined = " | ".join(s for s in notes_bits if s)
        table.add_row(
            t.date.isoformat(),
            t.location_name,
            t.jurisdiction,
            species,
            notes_combined,
        )
    console.print(table)


@app.command()
def profile(user: str | None = _USER_OPTION) -> None:
    """View and optionally edit your fishing profile."""
    db = get_db()
    user_id = _cli_user_id(db, user)
    # The profile file (data/user_profile.json) is user 1's; other users have a
    # stored home only.
    p = load_profile() if user_id == 1 else UserProfile(home_jurisdiction="CA-ON")
    stored_home = get_user_home(db, user_id)
    if stored_home is not None:
        p = p.model_copy(
            update={
                "home_location": stored_home[0],
                "home_jurisdiction": stored_home[1] or p.home_jurisdiction,
            }
        )
    _print_profile(p)

    if not typer.confirm("Edit profile?", default=False):
        return

    home_jurisdiction = typer.prompt("Home jurisdiction (ISO 3166-2)", default=p.home_jurisdiction)
    home_name = typer.prompt(
        "Home location name",
        default=p.home_location.name if p.home_location else "",
    )
    home_lat_raw = typer.prompt(
        "Home latitude",
        default=str(p.home_location.lat) if p.home_location else "",
    )
    home_lng_raw = typer.prompt(
        "Home longitude",
        default=str(p.home_location.lng) if p.home_location else "",
    )
    target_species_raw = typer.prompt(
        "Target species (comma-separated)",
        default=", ".join(p.target_species),
    )
    fishing_style = typer.prompt("Fishing style", default=p.fishing_style)
    preferences = typer.prompt("Preferences (free text)", default=p.preferences)

    home_location = None
    if home_name and home_lat_raw and home_lng_raw:
        home_location = Location(
            name=home_name,
            lat=float(home_lat_raw),
            lng=float(home_lng_raw),
        )

    updated = UserProfile(
        home_jurisdiction=home_jurisdiction,
        frequented_jurisdictions=p.frequented_jurisdictions,
        home_location=home_location,
        target_species=[s.strip() for s in target_species_raw.split(",") if s.strip()],
        gear=p.gear,
        budget=p.budget,
        fishing_style=fishing_style,
        preferences=preferences,
    )
    if user_id == 1:
        save_profile(updated)
    set_user_home(db, user_id, home_location, home_jurisdiction)
    console.print("[green]Profile saved.[/green]")


# ── ingest source isolation ───────────────────────────────────────────────────


class _SourceResult:
    """Outcome of one ingest source. Failure is data, not an exception."""

    __slots__ = ("name", "ok", "detail", "error")

    def __init__(self, name: str, ok: bool, detail: str = "", error: str = "") -> None:
        self.name = name
        self.ok = ok
        self.detail = detail
        self.error = error


def _run_source(
    results: list, name: str, announce: str, fn, *args, jurisdiction: str | None = "CA-ON", **kwargs
) -> object:
    """Run one ingest source in isolation.

    A single flaky source used to abort the whole run: a GBIF timeout took out
    thirteen unrelated sources, including the FMZ boundary layer the run was
    started for. Each source now fails on its own and the rest continue.

    Returns whatever the source returned, or None if it failed — callers must
    tolerate None rather than assume success.
    """
    import logging

    console.print(f"[dim]{announce}[/dim]")
    from src.services.ingest_runs import ingest_run

    with ingest_run(name, jurisdiction=jurisdiction) as run:
        try:
            value = fn(*args, **kwargs)
        except KeyboardInterrupt:
            raise  # never swallow the user's Ctrl-C
        except Exception as exc:  # noqa: BLE001 - isolation is the whole point
            logging.getLogger(__name__).error(
                "%s failed: %s: %s", name, type(exc).__name__, exc, exc_info=True
            )
            console.print(f"[red]  {name} FAILED — {type(exc).__name__}: {exc}[/red]")
            console.print("[dim]  continuing with the remaining sources…[/dim]")
            results.append(_SourceResult(name, False, error=f"{type(exc).__name__}: {exc}"))
            run.error = results[-1].error
            return None

        results.append(_SourceResult(name, True, detail=_describe_result(value)))
        return value


def _describe_result(value: object) -> str:
    """Short human summary of whatever a source returned."""
    if value is None:
        return "done"
    if isinstance(value, tuple):
        return ", ".join(str(v) for v in value)
    return str(value)


def _print_ingest_summary(results: list) -> None:
    """Show what landed and what did not. Never hide a failure in a wall of green."""
    table = Table(title="Ingest summary")
    table.add_column("Source", overflow="fold")
    table.add_column("Result")
    table.add_column("Detail", overflow="fold")
    for r in results:
        table.add_row(
            r.name,
            "[green]ok[/green]" if r.ok else "[red]FAILED[/red]",
            r.detail if r.ok else r.error,
        )
    console.print(table)

    failed = [r for r in results if not r.ok]
    if failed:
        console.print(
            f"[red]{len(failed)} of {len(results)} sources failed: "
            f"{', '.join(r.name for r in failed)}[/red]"
        )
        console.print(
            "[dim]Re-run to retry them; sources that succeeded are cached and will "
            "skip quickly.[/dim]"
        )
    else:
        console.print(f"[green]All {len(results)} sources succeeded.[/green]")


@app.command()
def ingest(
    radius_km: float = typer.Option(300.0, "--radius", help="Search radius in km"),
    days_back: int = typer.Option(
        90, "--days", help="How many days of iNaturalist history to pull"
    ),  # noqa: E501
    lat: float = typer.Option(None, "--lat", help="Override center latitude"),
    lng: float = typer.Option(None, "--lng", help="Override center longitude"),
    user: str | None = _USER_OPTION,
) -> None:
    """Pull fish observations from iNaturalist and GBIF near your home location."""
    from src.services.gbif import fetch_and_store as gbif_fetch_and_store
    from src.services.observations import fetch_and_store as inat_fetch_and_store
    from src.services.osm import fetch_and_store as osm_fetch_and_store
    from src.services.stream_gauge import fetch_and_store as wsc_fetch_and_store

    db = get_db()
    profile = _home_profile(db, _cli_user_id(db, user))

    if lat is not None and lng is not None:
        center_lat, center_lng = lat, lng
        center_name = f"({lat}, {lng})"
    elif profile.home_location:
        center_lat, center_lng = profile.home_location.lat, profile.home_location.lng
        center_name = profile.home_location.name
    else:
        console.print(
            "[red]Home location not set. Run `fishbot profile` or pass --lat/--lng.[/red]"
        )
        raise typer.Exit(1)

    import importlib as _importlib

    from src.services.benthic import ingest_benthic_data
    from src.services.ebird import fetch_and_store as ebird_fetch_and_store
    from src.services.geology import ingest_geology_data
    from src.services.hydrology import ingest_hydro_network
    from src.services.insights import seed_dispersal_insights
    from src.services.regulations import ingest_fmz_boundaries, ingest_regulations
    from src.services.species_ranges import load_and_store as species_load_and_store
    from src.services.stocking import ingest_stocking_data
    from src.services.water_quality import ingest_water_quality_data
    from src.storage.stream_temperature import is_data_loaded as _temp_loaded

    _parks = _importlib.import_module("src.ingest.global.provincial_parks")
    _cas = _importlib.import_module("src.ingest.global.ca_boundaries")
    _crown = _importlib.import_module("src.ingest.global.crown_land")

    from src.jurisdictions.geo import jurisdiction_for_coords

    results: list = []
    r = results  # every source below is isolated; one failure does not stop the rest

    _run_source(
        r,
        "iNaturalist",
        f"Fetching iNaturalist observations within {radius_km}km of {center_name}, "
        f"last {days_back} days…",
        inat_fetch_and_store,
        center_lat,
        center_lng,
        radius_km=radius_km,
        days_back=days_back,
        jurisdiction=jurisdiction_for_coords(center_lat, center_lng),
    )
    _run_source(
        r,
        "GBIF",
        f"Fetching GBIF institutional records within {radius_km}km of {center_name}…",
        gbif_fetch_and_store,
        center_lat,
        center_lng,
        radius_km=radius_km,
        jurisdiction=jurisdiction_for_coords(center_lat, center_lng),
    )
    _run_source(
        r,
        "WSC gauges",
        f"Fetching WSC stream gauge readings within {radius_km:.0f}km of {center_name}…",
        wsc_fetch_and_store,
        center_lat,
        center_lng,
        radius_km=radius_km,
        jurisdiction=jurisdiction_for_coords(center_lat, center_lng),
    )
    _run_source(
        r,
        "OpenStreetMap",
        f"Fetching OSM water features (50km) and access points (25km) near {center_name}…",
        osm_fetch_and_store,
        center_lat,
        center_lng,
        jurisdiction=jurisdiction_for_coords(center_lat, center_lng),
    )
    _run_source(
        r,
        "MNRF stocking",
        "Downloading MNRF fish stocking records (30-day cache)…",
        ingest_stocking_data,
    )
    _run_source(
        r,
        "Species ranges",
        "Loading Ontario species range database…",
        species_load_and_store,
    )
    from src.ingest.jurisdictions.ca_on.plugin import PLUGIN as _ON_PLUGIN

    if _ON_PLUGIN.sources["reddit"].status != "disabled":
        from src.services.reddit import fetch_and_store as reddit_fetch_and_store

        _run_source(
            r,
            "Reddit",
            "Fetching Reddit fishing community posts…",
            reddit_fetch_and_store,
        )
    _run_source(
        r,
        "Ontario Hydro Network",
        f"Fetching OHN stream segments and barriers ({radius_km:.0f}km bbox)…",
        ingest_hydro_network,
        center_lat,
        center_lng,
        radius_km,
    )
    _run_source(
        r,
        "Regulations",
        "Downloading and parsing the MNRF Fishing Regulations Summary…",
        ingest_regulations,
    )
    _run_source(
        r,
        "FMZ boundaries",
        "Downloading Ontario FMZ boundary polygons…",
        ingest_fmz_boundaries,
    )
    _run_source(
        r,
        "PWQMN water quality",
        "Downloading PWQMN water quality field data (2021–present)…",
        ingest_water_quality_data,
    )
    _run_source(
        r,
        "CABIN benthic",
        "Downloading CABIN benthic macroinvertebrate data…",
        ingest_benthic_data,
    )
    _run_source(
        r,
        "Geology",
        f"Fetching Ontario surficial geology within {radius_km:.0f}km of {center_name}…",
        ingest_geology_data,
        center_lat,
        center_lng,
        radius_km,
    )
    _run_source(
        r,
        "eBird",
        f"Fetching eBird piscivore observations within {radius_km:.0f}km of {center_name}…",
        ebird_fetch_and_store,
        center_lat,
        center_lng,
        radius_km,
        jurisdiction=jurisdiction_for_coords(center_lat, center_lng),
    )
    _run_source(
        r,
        "Dispersal insights",
        "Seeding waterfowl dispersal behavioral insights…",
        seed_dispersal_insights,
    )
    _run_source(
        r,
        "Provincial parks",
        f"Fetching Ontario Provincial Parks within 200km of {center_name}…",
        _parks.fetch_and_store,
        get_db(),
        center_lat,
        center_lng,
        radius_km=200.0,
    )
    _run_source(
        r,
        "CA boundaries",
        f"Fetching Conservation Authority boundaries within 200km of {center_name}…",
        _cas.fetch_and_store,
        get_db(),
        center_lat,
        center_lng,
        radius_km=200.0,
    )
    _run_source(
        r,
        "Crown land",
        f"Fetching Ontario Crown Land boundaries within 100km of {center_name}…",
        _crown.fetch_and_store,
        get_db(),
        center_lat,
        center_lng,
        radius_km=100.0,
    )

    if not _temp_loaded(get_db()):
        console.print(
            "[dim]Stream temperature: not loaded — run `make ingest-hydat` once to enable[/dim]"
        )

    _print_ingest_summary(results)

    # Check if SDM retraining is warranted based on new trip log data
    _check_sdm_retrain_needed(get_db())


@app.command(name="weekly-ingest")
def weekly_ingest(
    areas_file: str = typer.Option(
        None,
        "--areas",
        help="JSON file listing the areas to ingest (default: every jurisdiction plugin's areas)",
    ),
    only: str = typer.Option(
        None, "--only", help="Run only areas whose label contains this text (case-insensitive)"
    ),
    days_back: int = typer.Option(
        90, "--days", help="iNaturalist history to pull per area (0 = all history)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would run, fetch nothing"),
) -> None:
    """Ingest every area the jurisdiction plugins declare, one after another.

    Replaces the old weekly GitHub Action that POSTed each area to a hosted
    server. Runs ingest services against the local database in this CLI process.
    Exits non-zero if any dataset failed, so a cron job's
    mail or log shows it.
    """
    from pathlib import Path

    from src.services.area_ingest import IngestJobError, check_job, load_areas, run_area

    areas = load_areas(Path(areas_file) if areas_file else None)
    if only:
        areas = [a for a in areas if only.lower() in a.label.lower()]
        if not areas:
            console.print(f"[red]No area label contains {only!r}.[/red]")
            raise typer.Exit(1)

    jobs = [(a, s) for a in areas for s in a.sources]
    try:
        for a, s in jobs:
            check_job(a.jurisdiction, s)
    except IngestJobError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    if dry_run:
        table = Table(title=f"weekly-ingest plan ({len(jobs)} runs)")
        for col in ("Area", "Jurisdiction", "Source", "lat", "lng", "radius km"):
            table.add_column(col)
        for a, s in jobs:
            table.add_row(a.label, a.jurisdiction, s, str(a.lat), str(a.lng), str(a.radius_for(s)))
        console.print(table)
        return

    results = []
    for i, (a, s) in enumerate(jobs, 1):
        console.print(f"[dim]({i}/{len(jobs)}) {a.label} — {s}…[/dim]")
        results.append(run_area(a, s, days_back=days_back or None))

    table = Table(title="Weekly ingest summary")
    table.add_column("Area", overflow="fold")
    table.add_column("Source")
    table.add_column("Result")
    table.add_column("Detail", overflow="fold")
    for r in results:
        stored = ", ".join(f"{k}: {v}" for k, v in r.stored.items())
        failed = ", ".join(f"{k}: {v}" for k, v in r.failed.items())
        table.add_row(
            r.label,
            r.source,
            "[green]ok[/green]" if r.ok else "[red]FAILED[/red]",
            "; ".join(x for x in (stored, failed) if x),
        )
    console.print(table)

    failed_runs = [r for r in results if not r.ok]
    if failed_runs:
        console.print(f"[red]{len(failed_runs)} of {len(results)} runs had a failed dataset.[/red]")
        raise typer.Exit(1)
    console.print(f"[green]All {len(results)} runs succeeded.[/green]")


@app.command(name="ingest-source")
def ingest_source(
    jurisdiction: str = typer.Argument(..., help="ISO 3166-2 code, e.g. CA-BC"),
    source: str = typer.Argument(
        ..., help="Source name from the jurisdiction's plugin (e.g. hydro_network), or global"
    ),
    area: str = typer.Option(
        None, "--area", help="Label of a configured area for the jurisdiction"
    ),
    lat: float = typer.Option(None, "--lat", help="Ad-hoc area latitude (instead of --area)"),
    lng: float = typer.Option(None, "--lng", help="Ad-hoc area longitude (instead of --area)"),
    radius_km: float = typer.Option(None, "--radius", help="Search radius in km"),
    days_back: int = typer.Option(
        90, "--days", help="iNaturalist history for the global source (0 = all history)"
    ),
) -> None:
    """Run one source for one jurisdiction and area — the generic ingest.

    The sources a jurisdiction offers are declared in its plugin, so a new
    region is runnable here without touching this command. Region-wide sources
    (regulations, species ranges) need no area.
    """
    from src.services.area_ingest import IngestJobError, resolve_area, run_area

    try:
        target = resolve_area(jurisdiction, source, area, lat, lng, radius_km)
    except IngestJobError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    result = run_area(target, source, days_back=days_back or None)
    for name, count in result.stored.items():
        console.print(f"{name}: {count}")
    for name, error in result.failed.items():
        console.print(f"[red]{name} FAILED: {error}[/red]")
    if not result.ok:
        raise typer.Exit(1)
    console.print(f"[green]{target.label} — {source}: done.[/green]")


@app.command(name="ingest-hydat")
def ingest_hydat() -> None:
    """Derive stream thermal regime from PWQMN water quality readings in the database.

    Run after make ingest.
    """
    import importlib

    _hydat = importlib.import_module("src.ingest.global.hydat_temperature")
    from src.services.ingest_runs import ingest_run

    with ingest_run("HydAT temperature", jurisdiction="CA"):
        count = _hydat.derive_from_pwqmn(get_db())
    console.print(f"Derived thermal regime for {count} stations from PWQMN water quality data")


@app.command(name="audit-species-images")
def audit_species_images(
    out: str = typer.Option(
        "data/species_images/coverage_audit.csv", help="Where to write the coverage CSV."
    ),
) -> None:
    """Audit which species have a public-domain Raver illustration. Metadata only, no downloads."""
    import importlib
    from collections import Counter
    from pathlib import Path

    from src.services.species_image_audit import audit_species, write_csv

    species = importlib.import_module("src.ingest.jurisdictions.ca_on.species_ranges")
    rows = audit_species(species.load_species_database())
    write_csv(rows, Path(out))
    counts = Counter(r.status for r in rows)
    console.print(f"{len(rows)} species -> {out}: {dict(counts)}")


@app.command(name="sync-species-images")
def sync_species_images() -> None:
    """Rebuild the species_image table and the credits page from the committed image files."""
    from collections import Counter

    from src.services import species_images

    images = species_images.sync_species_images(get_db())
    page = species_images.write_credits_page(images)
    counts = Counter(i.status for i in images)
    console.print(f"{len(images)} species -> species_image table: {dict(counts)}")
    console.print(f"Credits page -> {page}")


@app.command(name="build-features")
def build_features() -> None:
    """Build the SDM feature matrix from all Phase 1 data layers."""
    import time

    from src.services.sdm_features import build_feature_matrix, coverage_fraction

    t0 = time.time()
    df = build_feature_matrix(get_db())
    elapsed = time.time() - t0
    pct = coverage_fraction(df) * 100
    console.print(
        f"Feature matrix: {len(df):,} segments, 16 features, {pct:.1f}% coverage ({elapsed:.1f}s)"
    )


@app.command(name="train-sdm")
def train_sdm() -> None:
    """Train Random Forest SDMs for 9 species. Research tool, off the request path.

    Loads the feature matrix from data/processed/sdm_feature_matrix.parquet,
    trains one calibrated RF model per species, reports spatial-CV AUC, and
    saves model joblibs to data/processed/sdm_models/.

    It no longer writes predictions to the database. The sdm_predictions table
    had exactly one reader — an exploration path that rendered its output as
    "Recorded nearby", which is a prediction wearing an observation's clothes —
    and that path is gone. What was left was a table accumulating rows nobody
    read, which is a trap: the next person to find it populated would
    reasonably assume it meant something.

    Reinstating a consumer is a deliberate decision to make then, with the
    AUC in front of you. It is one call to upsert_predictions when it happens.

    Expected runtime: 5–15 minutes.
    """
    import time
    from pathlib import Path as _Path

    import pandas as pd
    from rich.table import Table

    from src.services.sdm_training import (
        SPECIES_TO_TRAIN,
        save_model,
        train_species_model,
    )

    parquet = _Path("data/processed/sdm_feature_matrix.parquet")
    if not parquet.exists():
        console.print("[red]Feature matrix not found. Run `make build-features` first.[/red]")
        raise typer.Exit(1)

    db = get_db()
    console.print("[dim]Loading feature matrix…[/dim]")
    feature_matrix = pd.read_parquet("data/processed/sdm_feature_matrix.parquet")
    n_feat = len(feature_matrix.columns) - 3
    console.print(f"[dim]  {len(feature_matrix):,} segments, {n_feat} features[/dim]")

    results_table = Table(title="SDM Training Results")
    results_table.add_column("Species")
    results_table.add_column("n_presence", justify="right")
    results_table.add_column("n_absence", justify="right")
    results_table.add_column("CV AUC", justify="right")
    results_table.add_column("Status")

    total_t0 = time.time()
    trained = 0

    for species in SPECIES_TO_TRAIN:
        console.print(f"[dim]Training {species}…[/dim]")
        t0 = time.time()
        try:
            result = train_species_model(species, db, feature_matrix)
            save_model(result)

            elapsed = time.time() - t0
            # None means spatial CV had no usable fold — the model is
            # unvalidated, which must not render as a number.
            _auc = result.get("spatial_cv_auc")
            auc_str = f"{_auc:.3f}" if _auc is not None else "[yellow]unvalidated[/yellow]"
            results_table.add_row(
                species,
                str(result["n_presence"]),
                str(result["n_pseudo_absence"]),
                auc_str,
                f"[green]OK[/green] ({elapsed:.0f}s)",
            )
            trained += 1
        except ValueError as exc:
            elapsed = time.time() - t0
            results_table.add_row(species, "—", "—", "—", f"[yellow]Skipped: {exc}[/yellow]")
        except Exception as exc:
            elapsed = time.time() - t0
            results_table.add_row(species, "—", "—", "—", f"[red]Error: {exc}[/red]")

    total_elapsed = time.time() - total_t0
    console.print(results_table)
    console.print(
        f"[green]Trained {trained}/{len(SPECIES_TO_TRAIN)} models "
        f"in {total_elapsed:.0f}s — predictions stored in DB[/green]"
    )


@app.command(name="sdm-contributions")
def sdm_contributions() -> None:
    """Show how many trip log catches contribute to each SDM model."""
    import os

    import joblib

    model_dir = "data/processed/sdm_models"
    if not os.path.isdir(model_dir):
        console.print("[red]No models found. Run `make train-sdm` first.[/red]")
        raise typer.Exit(1)

    bundles = []
    for f in sorted(os.listdir(model_dir)):
        if not f.endswith(".joblib"):
            continue
        b = joblib.load(os.path.join(model_dir, f))
        bundles.append(b)

    if not bundles:
        console.print("[red]No .joblib model files found in data/processed/sdm_models.[/red]")
        raise typer.Exit(1)

    from rich.table import Table

    tbl = Table(title="SDM Training Data — Trip Log Contributions")
    tbl.add_column("Species", min_width=30)
    tbl.add_column("iNat", justify="right")
    tbl.add_column("GBIF", justify="right")
    tbl.add_column("Trip Log", justify="right")
    tbl.add_column("Total Pres.", justify="right")
    tbl.add_column("CV AUC", justify="right")

    for b in bundles:
        species = b.get("species", "?")
        n_inat = b.get("n_inat", "?")
        n_gbif = b.get("n_gbif", "?")
        n_trip = b.get("n_trip_log", 0)
        n_pres = b.get("n_presence", "?")
        auc = b.get("spatial_cv_auc", None)
        auc_str = f"{auc:.3f}" if auc is not None else "?"
        trip_str = f"[green]{n_trip}[/green]" if n_trip > 0 else str(n_trip)
        tbl.add_row(species, str(n_inat), str(n_gbif), trip_str, str(n_pres), auc_str)

    console.print(tbl)
    console.print("\n[dim]Run 'fishbot train-sdm' to retrain with current trip log data.[/dim]")


@app.command(name="compute-access")
def compute_access() -> None:
    """Compute access scores for all OHN stream segments.

    Requires the feature matrix (make build-features) and provincial parks ingest.
    Scores are cached to data/processed/access_scores.parquet.
    """
    import time
    from pathlib import Path as _Path

    import numpy as np
    import pandas as pd

    from src.services.accessibility import compute_access_scores

    parquet = _Path("data/processed/sdm_feature_matrix.parquet")
    if not parquet.exists():
        console.print("[red]Feature matrix not found. Run `make build-features` first.[/red]")
        raise typer.Exit(1)

    db = get_db()
    console.print("[dim]Loading feature matrix…[/dim]")
    feature_matrix = pd.read_parquet(parquet)

    t0 = time.time()
    console.print(f"[dim]Scoring {len(feature_matrix):,} segments…[/dim]")
    scores = compute_access_scores(db, feature_matrix)
    elapsed = time.time() - t0

    q = np.quantile(scores.values, [0.25, 0.5, 0.75])
    park_count = 0
    if "provincial_parks" in db.table_names():
        park_count = db.execute("SELECT COUNT(*) FROM provincial_parks").fetchone()[0]

    console.print(
        f"[green]Access scores computed for {len(scores):,} segments in {elapsed:.1f}s[/green]"
    )
    console.print(f"Score distribution — Q1: {q[0]:.3f} | median: {q[1]:.3f} | Q3: {q[2]:.3f}")
    console.print(
        f"Parks loaded: {park_count} | Scores cached to data/processed/access_scores.parquet"  # noqa: E501
    )


@app.command(name="ingest-fmz")
def ingest_fmz() -> None:
    """Download just the Ontario FMZ boundary polygons.

    Separate from `ingest` so one flaky source does not force a full re-run:
    zone resolution fails closed without this layer, so it is worth being able
    to fetch on its own.
    """
    from src.services.regulations import ingest_fmz_boundaries

    console.print("[dim]Downloading Ontario FMZ boundary polygons…[/dim]")
    from src.services.ingest_runs import ingest_run

    with ingest_run("FMZ boundaries", jurisdiction="CA-ON"):
        n = ingest_fmz_boundaries()
    if n:
        console.print(f"[green]FMZ boundaries stored: {n} zones[/green]")
    else:
        console.print("[red]No FMZ boundaries fetched — zone resolution stays closed.[/red]")


@app.command(name="load-species-ranges")
def load_species_ranges() -> None:
    """Load the 69-species Ontario range file into species_ranges.

    Every row arrives with unverified conservation status. Run
    `verify-species-status` afterwards to verify the species a registry covers.
    """
    from src.services.species_ranges import load_and_store

    n = load_and_store()
    if not n:
        console.print(
            "[red]No species loaded — data/processed/ontario_species_ranges.json missing?[/red]"
        )
        raise typer.Exit(1)
    console.print(f"[green]species_ranges loaded: {n} species[/green]")


_REGISTRY_DIR = "data/registry"
_DEFAULT_REGISTRY = f"{_REGISTRY_DIR}/cosewic_2024.csv"


@app.command(name="verify-species-status")
def verify_species_status(
    file: str = typer.Option(
        _DEFAULT_REGISTRY,
        "--file",
        help=f"Registry export, CSV or JSON. Exports live in {_REGISTRY_DIR}/.",
    ),
    source: str = typer.Option(
        "",
        "--source",
        help="Citation. Defaults to the export's own 'source' column.",
    ),
    url: str = typer.Option(
        "",
        "--url",
        help="Public URL. Defaults to the export's own 'source_url' column.",
    ),
) -> None:
    """Apply conservation statuses from a downloaded COSEWIC/SARA registry export.

    Species not present in the export stay unverified and keep failing closed.

    The citation is read off the file unless overridden. The exports written
    for this command name their own source and URL on every row, and retyping
    them is how a run stamps the wrong citation onto a status.
    """
    from pathlib import Path as _P

    from src.services.status_verification import (
        apply_verified_statuses,
        load_registry_file,
        registry_citation,
    )

    path = _P(file)
    if not path.exists():
        console.print(f"[red]No such file: {path}[/red]")
        if file == _DEFAULT_REGISTRY:
            console.print(f"[dim]Put a registry export in {_REGISTRY_DIR}/, or pass --file.[/dim]")
        raise typer.Exit(1)

    db = get_db()
    registry = load_registry_file(path)

    file_source, file_url = registry_citation(registry)
    source = source or file_source or ""
    url = url or file_url or ""
    if not source or not url:
        # apply_verified_statuses refuses without both, but failing here says
        # which half is missing and where it was looked for.
        console.print(
            "[red]No citation. The export carries no consistent source/source_url "
            "column, so pass --source and --url explicitly.[/red]"
        )
        raise typer.Exit(1)
    console.print(f"[dim]Citation:               {source}[/dim]")

    summary = apply_verified_statuses(db, registry, source=source, source_url=url)

    # Every count prints every run. "Verified: 0" is a legitimate outcome here,
    # so without the skip counts beside it there is nothing to distinguish a
    # narrow export from a join that matched nothing — which is exactly how a
    # name-column mismatch went unnoticed until someone read the source.
    console.print(f"[dim]Registry entries read:  {summary['registry_entries']:,}[/dim]")
    console.print(f"[green]Verified:               {summary['verified']:,}[/green]")
    console.print(f"[yellow]Left unverified:        {summary['left_unverified']:,}[/yellow]")
    console.print(f"[dim]Not in registry:        {summary['skipped_not_in_registry']:,}[/dim]")
    console.print(f"[dim]Matched, no status:     {summary['matched_no_usable_status']:,}[/dim]")

    unmatched = summary["unmatched_registry_entries"]
    if unmatched:
        console.print(
            f"[yellow]Registry entries that matched no species ({len(unmatched)}):[/yellow]"
        )
        for name in unmatched[:15]:
            console.print(f"   {name}")

    if summary["registry_entries"] and summary["verified"] == 0:
        console.print(
            "[red]Nothing matched. The registry and species_ranges do not share "
            "a name column — check the header of your export.[/red]"
        )

    cleared = summary["cleared_generated_statuses"]
    if cleared:
        console.print(
            f"[dim]Cleared generated statuses the registry did not cover "
            f"({len(cleared)}) — they would otherwise sit under the new "
            f"citation:[/dim]"
        )
        for c in cleared[:10]:
            console.print(f"   {c}")

    if summary["rejected_values"]:
        console.print(f"[red]Rejected values ({len(summary['rejected_values'])}):[/red]")
        for r in summary["rejected_values"][:10]:
            console.print(f"   {r}")
    console.print(summary["note"])


@app.command(name="compute-untapped")
def compute_untapped() -> None:
    """Compute untapped potential: (1 - pressure) × access × structure × remoteness.

    Gated by plausibility — segments with affirmative evidence of not being
    fishable water score 0. There is no habitat term and no species filter:
    the ranking measures how unreported a stretch is, not whether fish are in it.

    Requires access scores (make compute-access).
    Shows top 5 results sorted by untapped_score.
    """
    import time
    from pathlib import Path as _Path

    import pandas as pd
    from rich.table import Table

    from src.services.untapped_potential import compute_untapped_potential

    parquet = _Path("data/processed/sdm_feature_matrix.parquet")
    if not parquet.exists():
        console.print("[red]Feature matrix not found. Run `make build-features` first.[/red]")
        raise typer.Exit(1)

    db = get_db()
    console.print("[dim]Loading feature matrix…[/dim]")
    feature_matrix = pd.read_parquet(parquet)

    t0 = time.time()
    console.print("[dim]Computing untapped potential…[/dim]")
    try:
        df = compute_untapped_potential(db, feature_matrix)
    except FileNotFoundError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)
    elapsed = time.time() - t0

    console.print(
        f"[green]Untapped potential computed for {len(df):,} segments in {elapsed:.1f}s[/green]"
    )

    top = df[df["untapped_score"] > 0].head(5)
    if top.empty:
        console.print("[yellow]No segments with non-zero untapped score found.[/yellow]")
        return

    table = Table(title="Top 5 Untapped Water")
    table.add_column("Name", overflow="fold")
    table.add_column("Order", justify="right")
    table.add_column("Access", justify="right")
    table.add_column("Pressure", justify="right")
    table.add_column("Untapped", justify="right")
    table.add_column("Lat/Lng")

    for _, row in top.iterrows():
        name = str(row["watercourse_name"]) if row["watercourse_name"] else "(unnamed)"
        table.add_row(
            name,
            str(int(row["stream_order"])) if not pd.isna(row["stream_order"]) else "—",
            f"{row['access_score']:.3f}",
            f"{row['observation_pressure']:.3f}",
            f"{row['untapped_score']:.4f}",
            f"{row['centroid_lat']:.4f}, {row['centroid_lng']:.4f}",
        )

    console.print(table)


@app.command()
def context(
    clear: bool = typer.Option(False, "--clear", help="Clear the angler context"),
    user: str | None = _USER_OPTION,
) -> None:
    """View or clear the persistent angler context document."""
    from src.storage.angler_context import load_context, save_context

    db = get_db()
    user_id = _cli_user_id(db, user)

    if clear:
        save_context(db, "", user_id=user_id)
        console.print("[green]Angler context cleared.[/green]")
        return

    ctx = load_context(db, user_id=user_id)
    if not ctx:
        console.print(
            "[dim]No angler context yet. Start chatting and it will build up automatically.[/dim]"
        )
        return

    console.print("\n=== FishBot knows this about you ===\n")
    console.print(ctx)
    console.print("\n====================================")
    console.print("[dim]Run 'fishbot context --clear' to reset.[/dim]")


@app.command()
def history(
    sessions: int = typer.Option(5, "--sessions", "-n", help="Number of sessions to show"),
    user: str | None = _USER_OPTION,
) -> None:
    """Show recent chat sessions."""
    db = get_db()
    user_id = _cli_user_id(db, user)
    rows = list(
        db.execute(
            """
        SELECT session_id, started_at, turn_count, summary
        FROM chat_sessions
        WHERE turn_count > 1 AND user_id = ?
        ORDER BY started_at DESC
        LIMIT ?
    """,
            [user_id, sessions],
        ).fetchall()
    )

    if not rows:
        console.print("[dim]No chat sessions yet.[/dim]")
        return

    for session_id, started_at, turn_count, summary in rows:
        console.print(f"\n{'=' * 60}")
        console.print(f"Session: {started_at[:16]}  ({turn_count} turns)")
        if summary:
            console.print(f"\n{summary}")
        else:
            console.print("[dim](no summary yet)[/dim]")


@app.command()
def beta_status(
    api_url: str = typer.Option("http://127.0.0.1:8000", help="API to probe for readiness."),
    log_file: Path | None = typer.Option(
        None, "--log-file", envvar="FISHDEX_LOG_FILE", help="Local API JSON log file."
    ),
) -> None:
    """Print beta readiness and activity across all users (operator only)."""
    import httpx

    from src.services.admin_dashboard import build_beta_status, count_recent_5xx

    try:
        response = httpx.get(f"{api_url.rstrip('/')}/health/ready", timeout=5.0)
        if response.status_code in (200, 503):
            readiness = response.json()["status"]
        else:
            readiness = f"unavailable (HTTP {response.status_code})"
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        readiness = "unavailable (readiness endpoint not reachable or invalid)"

    db = get_db()
    try:
        status = build_beta_status(db)
    finally:
        db.conn.close()
    lines = [f"Readiness: {readiness}", f"Users: {len(status['users'])}"]
    lines.extend(
        f"  {user['username']}: last seen {user['last_seen_at'] or 'never'}"
        for user in status["users"]
    )
    lines.extend(
        [
            f"Sessions logged (7 days): {status['sessions_7_days']}",
            f"Model spend (7 days, estimated USD): ${status['estimated_usd_7_days']:.4f} "
            f"({status['unpriced_calls_7_days']} unpriced calls)",
            f"Unread feedback: {status['unread_feedback']}",
        ]
    )
    run = status["last_ingest_run"]
    lines.append(
        f"Last ingest run: #{run['id']} {run['source']} {run['started_at']} {run['status']}"
        if run
        else "Last ingest run: none"
    )
    errors = count_recent_5xx(log_file)
    lines.append(
        f"5xx log lines (1 day): {errors}"
        if errors is not None
        else "5xx log lines (1 day): unavailable (provide readable local logs with --log-file)"
    )
    console.print("\n".join(lines), markup=False, highlight=False)


@app.command()
def usage(days: int = typer.Option(7, "--days", "-d", help="Number of days to show")) -> None:
    """Show model usage and estimated cost for the last N days, from the llm_usage ledger."""
    db = get_db()
    window = f"ts >= DATE('now', '-{days} days')"
    rows = db.execute(f"""
        SELECT DATE(ts), SUM(input_tokens), SUM(output_tokens), COUNT(*),
               SUM(est_usd), COUNT(*) - COUNT(est_usd)
        FROM llm_usage WHERE {window} GROUP BY DATE(ts) ORDER BY 1 DESC
    """).fetchall()

    if not rows:
        console.print("No usage data yet.")
        return

    console.print(f"\nModel usage — last {days} days\n")
    console.print(
        f"{'Day':<12} {'Input':>10} {'Output':>10} {'Calls':>6} {'Est. USD':>10} {'Unpriced':>8}"
    )
    console.print("-" * 52)
    for day, inp, out, calls, usd, unpriced in rows:
        estimate = "unknown" if usd is None else f"{usd:.4f}"
        console.print(f"{day:<12} {inp:>10,} {out:>10,} {calls:>6} {estimate:>10} {unpriced:>8}")

    console.print("\nBy caller (Est. USD, Unpriced):")
    for caller, calls, usd, unpriced in db.execute(f"""
        SELECT caller, COUNT(*), SUM(est_usd), COUNT(*) - COUNT(est_usd)
        FROM llm_usage WHERE {window}
        GROUP BY caller ORDER BY SUM(est_usd) DESC
    """).fetchall():
        estimate = "unknown" if usd is None else f"{usd:.4f}"
        console.print(f"  {caller:<44} {calls:>6} {estimate:>10} {unpriced:>8}")
    console.print("\n(Estimates priced per call at write time — Anthropic's console is the bill.)")


@app.command(name="cache-status")
def cache_status() -> None:
    """Show synthesis cache contents and hit rates."""
    db = get_db()
    try:
        rows = list(
            db.execute("""
            SELECT location_name, cache_key, hit_count, computed_at,
                   LENGTH(synthesis) as synthesis_chars
            FROM segment_synthesis
            ORDER BY hit_count DESC, computed_at DESC
        """).fetchall()
        )
    except Exception:
        console.print("No synthesis cache entries yet.")
        return

    if not rows:
        console.print("Synthesis cache is empty.")
        return

    from rich.table import Table

    tbl = Table(title=f"Synthesis Cache — {len(rows)} entries")
    tbl.add_column("Location", min_width=35)
    tbl.add_column("Hits", justify="right")
    tbl.add_column("Size", justify="right")
    tbl.add_column("Computed")

    for row in rows:
        name = str(row[0] or row[1] or "unknown")[:34]
        hits = str(row[2] or 0)
        chars = str(row[4] or 0)
        computed = str(row[3] or "")[:19]
        tbl.add_row(name, hits, chars, computed)

    console.print(tbl)
    total_hits = sum(r[2] or 0 for r in rows)
    console.print(f"\nTotal cache hits: {total_hits}")
    console.print("[dim]Run 'fishbot cache-clear' to reset the cache.[/dim]")


@app.command(name="cache-clear")
def cache_clear() -> None:
    """Clear the synthesis cache (forces fresh analysis on next query)."""
    db = get_db()
    try:
        count = db.execute("SELECT COUNT(*) FROM segment_synthesis").fetchone()[0]
        db.execute("DELETE FROM segment_synthesis")
        db.conn.commit()
        console.print(f"Cleared {count} cache entries.")
    except Exception as e:
        console.print(f"[red]Error clearing cache: {e}[/red]")


@app.command(name="tool-stats")
def tool_stats(days: int = typer.Option(7, "--days", "-d", help="Number of days to show")) -> None:
    """Show which tools are being called most over the last N days."""
    db = get_db()
    rows = list(
        db.execute(f"""
        SELECT tool_name,
               COUNT(*) as calls,
               COUNT(DISTINCT session_id) as sessions
        FROM tool_usage
        WHERE timestamp >= datetime('now', '-{days} days')
        GROUP BY tool_name
        ORDER BY calls DESC
    """).fetchall()
    )

    if not rows:
        console.print(f"No tool usage data in the last {days} days.")
        return

    from rich.table import Table

    tbl = Table(title=f"Tool Usage — last {days} days")
    tbl.add_column("Tool", min_width=45)
    tbl.add_column("Calls", justify="right")
    tbl.add_column("Sessions", justify="right")

    for r in rows:
        tbl.add_row(r[0], str(r[1]), str(r[2]))

    console.print(tbl)


@app.command()
def invite(note: str = typer.Option("", "--note", "-n", help="Note for this invite code")) -> None:
    """Generate an invite code for a friend."""
    from src.auth.auth import generate_invite_code

    db = get_db()
    code = generate_invite_code(db, created_by=1, note=note)
    console.print(f"\n[green]Invite code: [bold]{code}[/bold][/green]")
    console.print("Redeem it with POST /auth/signup on the API (wherever `make serve` runs)")
    console.print(
        f"They enter: [bold]{code}[/bold] + choose a username + answer every onboarding question"
    )
    if note:
        console.print(f"Note: {note}")


@app.command("revoke-tokens")
def revoke_tokens(
    user: str = typer.Option(..., "--user", "-u", help="Username whose sessions to revoke"),
) -> None:
    """Sign a user out everywhere: delete every session token they hold."""
    from src.auth.auth import revoke_user_tokens

    db = get_db()
    row = next(db["users"].rows_where("LOWER(username) = ?", [user.lower()]), None)
    if not row:
        console.print(f"[red]No user named {user!r}.[/red]")
        raise typer.Exit(1)
    n = revoke_user_tokens(db, row["id"])
    console.print(f"[green]Revoked {n} session(s) for {row['username']}.[/green]")


def _operator_user(db, username: str) -> tuple[int, str]:
    """Resolve the named account for an operator tool; never guesses a default."""
    uid = _cli_user_id(db, username)
    return uid, db.execute("SELECT username FROM users WHERE id = ?", [uid]).fetchone()[0]


@app.command("delete-user")
def delete_user(
    username: str = typer.Argument(..., help="Account to remove"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would go; delete nothing"),
) -> None:
    """Remove an account: every personal row and every photo file they uploaded."""
    from src.services.photo_storage import PHOTOS_DIR
    from src.storage.ownership import delete_user_data

    db = get_db()
    uid, name = _operator_user(db, username)
    result = delete_user_data(db, uid, PHOTOS_DIR, dry_run=dry_run)
    verb = "Would remove" if dry_run else "Removed"
    for table, n in sorted(result["rows"].items()):
        console.print(f"  {table}: {n}")
    console.print(
        f"[green]{verb}[/green] {sum(result['rows'].values())} rows and "
        f"{result['photos']} photo file(s) for {name}."
    )


@app.command("export-users")
def export_users_command(
    out: Path = typer.Option(..., "--out", help="New private SQLite backup file"),
) -> None:
    """Back up every personal table for all accounts; exclude shared corpus/map data."""
    import sqlite3

    from src.storage.backup import export_users
    from src.storage.database import DB_PATH

    try:
        counts = export_users(DB_PATH, out)
    except (OSError, ValueError, sqlite3.Error) as exc:
        console.print(f"[red]Export failed:[/red] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"[green]Exported {len(counts)} personal tables[/green] to {out}")
    for table, count in counts.items():
        console.print(f"{table}: {count}")


@app.command("export-user")
def export_user(
    username: str = typer.Argument(..., help="Account to export"),
    out: str = typer.Option(..., "--out", "-o", help="JSON file to write"),
) -> None:
    """Write an account's profile, sessions, stops, catches, pins and chat as JSON."""
    import json
    import os
    from pathlib import Path

    from src.storage.ownership import export_user_data

    db = get_db()
    uid, name = _operator_user(db, username)
    payload = export_user_data(db, uid)
    # Private data: owner-only file, created before any content lands in it.
    fd = os.open(Path(out), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, default=str)
    console.print(
        f"[green]Exported {name}[/green] to {out}: "
        + ", ".join(f"{t} {n}" for t, n in payload["counts"].items())
    )


@app.command()
def users() -> None:
    """List all registered users and their usage."""
    from rich.table import Table

    db = get_db()
    try:
        rows = list(
            db.execute("""
            SELECT u.id, u.username, u.display_name, u.role,
                   u.created_at,
                   COALESCE(SUM(du.message_count), 0) as total_messages
            FROM users u
            LEFT JOIN daily_usage du ON du.user_id = u.id
            GROUP BY u.id
            ORDER BY u.id
        """).fetchall()
        )
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        return

    if not rows:
        console.print("[dim]No users yet.[/dim]")
        return

    tbl = Table(title="Registered Users")
    tbl.add_column("ID", justify="right")
    tbl.add_column("Username")
    tbl.add_column("Display Name")
    tbl.add_column("Role")
    tbl.add_column("Joined")
    tbl.add_column("Total Msgs", justify="right")

    for r in rows:
        tbl.add_row(str(r[0]), r[1], r[2] or "", r[3] or "", (r[4] or "")[:10], str(r[5]))

    console.print(tbl)


@app.command(name="create-test-anglers")
def create_test_anglers_cmd() -> None:
    """Make local test anglers (regular, explorer, pond lover) through the real sign-up path.

    Uses the stand-in onboarding questions and canned answers, which only ever run on
    this machine. Prints each angler's token. Run `reset-test-anglers` to remove them.
    """
    from src.services.questionnaire import load_canned_answers, load_question_set
    from src.services.test_anglers import create_test_anglers

    db = get_db()
    questions = load_question_set(allow_stand_in=True)
    results = create_test_anglers(db, questions, load_canned_answers())
    failed = False
    for r in results:
        if r["created"]:
            console.print(
                f"[green]{r['username']}[/green]  user {r['user_id']}  token {r['token']}"
            )
        elif r["error"] is None:
            console.print(
                f"[yellow]{r['username']} already exists; run reset-test-anglers first[/yellow]"
            )
        else:
            failed = True
            console.print(f"[red]{r['username']} not created:[/red] {r['error']}")
    if failed:
        console.print(
            "[red]The canned answers in data/questionnaire/stand_in_test_anglers.json "
            "must match the questions in data/questionnaire/questions.json.[/red]"
        )
        raise typer.Exit(1)


@app.command(name="reset-test-anglers")
def reset_test_anglers_cmd() -> None:
    """Delete every test angler (username starting test_) and their data."""
    from src.services.test_anglers import reset_test_anglers

    removed = reset_test_anglers(get_db())
    if not removed:
        console.print("No test anglers to remove.")
        return
    console.print(
        "[green]Removed:[/green] " + ", ".join(f"{t} {n}" for t, n in sorted(removed.items()))
    )


@app.command()
def token() -> None:
    """Get or refresh the admin Bearer token for the web API."""
    import sys

    sys.path.insert(0, "src")
    from src.storage.database import ensure_schema
    from src.storage.database import get_db as _get_db

    db = _get_db()
    ensure_schema(db)

    try:
        user = next(db["users"].rows_where("id = 1"), None)
        if not user:
            console.print("No admin user found.")
            return

        from src.auth.auth import create_session

        new_token = create_session(db, 1)

        console.print("\n[green]Admin token (valid 90 days):[/green]")
        console.print(f"Bearer {new_token}")
        console.print("\n[dim]Save this. Use it to generate invite codes:[/dim]")
        console.print("curl -X POST http://localhost:8000/admin/invite \\")
        console.print(f'  -H "Authorization: Bearer {new_token}" \\')
        console.print('  -d \'{"note": "friendsname"}\'')
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")


def _check_sdm_retrain_needed(db) -> None:
    """
    Check if any species has enough new trip log presence records to
    warrant retraining. Threshold: new trip log points > 20% of existing
    iNat+GBIF count for that species.
    Prints a recommendation but does NOT auto-retrain.
    """
    import json
    import os

    import joblib

    model_dir = "data/processed/sdm_models"
    if not os.path.exists(model_dir):
        return

    try:
        from src.services.species_mapping import COMMON_TO_SCIENTIFIC

        # Count trip log catches per species (productive stops only)
        trip_counts: dict[str, int] = {}
        stops = list(
            db.execute("""
            SELECT species_caught FROM stops WHERE was_productive = 1
        """).fetchall()
        )

        for (sc_json,) in stops:
            species_list = json.loads(sc_json or "[]")
            for common in species_list:
                clean = common.lower().replace("(uncertain)", "").strip()
                sci = COMMON_TO_SCIENTIFIC.get(clean)
                if sci:
                    trip_counts[sci] = trip_counts.get(sci, 0) + 1

        # Compare against model training data
        retrain_candidates = []
        for f in os.listdir(model_dir):
            if not f.endswith(".joblib"):
                continue
            b = joblib.load(os.path.join(model_dir, f))
            species = b.get("species")
            n_inat = b.get("n_inat", 0) or 0
            n_gbif = b.get("n_gbif", 0) or 0
            n_trip = b.get("n_trip_log", 0) or 0
            current_trip = trip_counts.get(species, 0)
            baseline = n_inat + n_gbif

            if baseline > 0 and current_trip > 0:
                threshold = baseline * 0.20
                new_points = current_trip - n_trip
                if new_points >= threshold:
                    retrain_candidates.append((species, new_points, baseline))

        if retrain_candidates:
            console.print("\n[yellow][SDM] Retraining recommended for:[/yellow]")
            for species, new_pts, baseline in retrain_candidates:
                pct = int(new_pts / baseline * 100)
                console.print(
                    f"  [yellow]{species}: +{new_pts} new trip log points "
                    f"({pct}% of {baseline} iNat+GBIF records)[/yellow]"
                )
            console.print("[yellow][SDM] Run 'uv run fishbot train-sdm' to retrain.[/yellow]")
        else:
            console.print(
                "[dim][SDM] No retraining needed — trip log growth below threshold.[/dim]"
            )

    except Exception as e:
        console.print(f"[dim][SDM] Retrain check failed: {e}[/dim]")


def _print_profile(p: UserProfile) -> None:
    home = p.home_location
    home_str = f"{home.name} ({home.lat}, {home.lng})" if home else "(not set)"
    species = ", ".join(p.target_species) or "(none)"
    body_lines = [
        f"Home jurisdiction: {p.home_jurisdiction}",
        f"Home location: {home_str}",
        f"Target species: {species}",
        f"Fishing style: {p.fishing_style or '(not set)'}",
        f"Preferences: {p.preferences or '(none)'}",
    ]
    if p.frequented_jurisdictions:
        body_lines.append(f"Also fishes: {', '.join(p.frequented_jurisdictions)}")
    if p.gear:
        body_lines.append(f"Gear: {p.gear}")
    if p.budget is not None:
        body_lines.append(f"Annual budget: ${p.budget}")
    console.print(Panel("\n".join(body_lines), title="Profile", border_style="cyan"))


@app.command(name="ingest-trca")
def ingest_trca() -> None:
    """Ingest TRCA fish community survey data (abundance + sampling events)."""
    import importlib

    from src.services.ingest_runs import ingest_run
    from src.storage.fish_surveys import upsert_fish_surveys

    db = get_db()
    with ingest_run("TRCA fish community surveys", jurisdiction="CA-ON", db=db) as run:
        trca = importlib.import_module("src.ingest.jurisdictions.ca_on.trca_surveys")
        url = trca.resolve_csv_url()
        if not url:
            console.print("[red]Could not resolve the TRCA fish community CSV.[/red]")
            console.print("[dim]Run with -v: discovery logs the available resource names.[/dim]")
            raise typer.Exit(1)

        path = trca.download_survey_csv(url)
        if path is None:
            console.print("[red]Download failed.[/red]")
            raise typer.Exit(1)

        records = trca.parse_survey_records(path, source_url=url)
        written = upsert_fish_surveys(db, records)
        run.record(
            fetched=max(len(records), 1),
            stored=written,
            skipped=max(len(records) - written, 0),
            empty=1 if not records else 0,
        )

    n_events = db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM fish_surveys GROUP BY station_name, visit_date)"
    ).fetchone()[0]

    table = Table(title="TRCA fish community survey")
    table.add_column("metric")
    table.add_column("value", justify="right")
    table.add_row("records parsed", str(len(records)))
    table.add_row("new rows written", str(written))
    table.add_row("rows in table", str(db["fish_surveys"].count))
    table.add_row("sampling events", str(n_events))
    console.print(table)


@app.command("exposures")
def exposures(user: str = typer.Option(..., "--user", help="Username to summarize")) -> None:
    """Print how many surfaced places were later visited within 300 metres."""
    from src.storage.exposures import exposure_counts

    db = get_db()
    row = db.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", [user]).fetchone()
    if row is None:
        console.print(f"[red]Unknown user: {user}[/red]")
        raise typer.Exit(1)
    shown, visited = exposure_counts(db, row[0])
    console.print(f"{user}: {shown} shown, {visited} visited within 300 m")


@app.command(name="harvest-ca")
def harvest_ca() -> None:
    """Probe Conservation Authority portals for publishable fish data.

    Discovery only -- writes no records. Free to run on a schedule: plain HTTP,
    no model calls. The report names any authority publishing fish data that has
    no adapter yet, which is the only part needing a human.
    """
    import importlib

    h = importlib.import_module("src.ingest.jurisdictions.ca_on.ca_harvest")
    results = h.harvest()
    path = h.write_report(results)

    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1

    meanings = {
        "adapted": "adapter exists",
        "catalogue_found": "catalogue responds, not yet adapted",
        "no_catalogue": "site up, no machine-readable index",
        "needs_url": "[yellow]unchecked[/yellow] - no website recorded",
    }
    table = Table(title="Conservation Authority portal harvest")
    table.add_column("status")
    table.add_column("count", justify="right")
    table.add_column("meaning")
    for status, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        table.add_row(status, str(n), meanings.get(status, ""))
    console.print(table)

    actionable = [r for r in results if r.status == "catalogue_found" and r.fish_datasets]
    if actionable:
        console.print()
        console.print("[green]Publishes fish data, no adapter yet:[/green]")
        for r in actionable:
            console.print(f"  {r.name}")
            for d in r.fish_datasets[:5]:
                console.print(f"    [dim]{d}[/dim]")
    else:
        console.print()
        console.print("[dim]No newly adaptable sources found.[/dim]")
    console.print(f"[dim]Report: {path}[/dim]")


@app.command(name="build-stretches")
def build_stretches_cmd(
    curation: str = typer.Option(
        "data/curation/stretches_ca_on.toml", "--curation", help="Curation file to build from."
    ),
    show_candidates: int = typer.Option(
        10, "--candidates", help="How many uncovered candidates to print as curation entries."
    ),
) -> None:
    """Rebuild the explore map's named fishing stretches from the curation file.

    Fetches the OHN network for the file's build area (cached 30 days), traces
    every curated stretch through it, and replaces the stored set. Then rebuilds
    each stretch's anchors — confluences, dams, lake mouths, access points — from
    the same network and OpenStreetMap (also cached). Exits 1 if any curated
    stretch failed to build.
    """
    from pathlib import Path

    from src.services.stretch_anchors import build_anchors
    from src.services.stretches import (
        build_stretches,
        candidate_toml,
        load_curation,
        load_network,
        resolve_lake_shapes,
    )

    db = get_db()
    loaded = load_curation(Path(curation))
    segments = load_network(loaded)
    lakes = resolve_lake_shapes(loaded)
    report = build_stretches(db, Path(curation), segments, lakes=lakes)

    table = Table(title=f"Fishing stretches — {report.jurisdiction}")
    table.add_column("metric")
    table.add_column("value", justify="right")
    table.add_row("network segments", f"{report.network_segments:,}")
    table.add_row("curated stretches", str(report.curated_total))
    table.add_row("built", str(len(report.built)))
    table.add_row("disabled", str(len(report.disabled)))
    table.add_row("failed", str(len(report.failed)))
    table.add_row("lines clipped at a lake", str(len(report.clipped_m)))
    table.add_row("segments assigned", f"{report.segments_assigned:,}")
    table.add_row("candidates clustered", str(report.candidates_total))
    table.add_row("candidates not covered", str(len(report.uncovered_candidates)))
    console.print(table)

    for issue in report.issues:
        colour = "red" if issue.blocking else "yellow"
        console.print(f"[{colour}]{issue.stretch_id}: {issue.kind}[/{colour}] {issue.detail}")

    if report.uncovered_candidates and show_candidates > 0:
        console.print()
        console.print(
            "[dim]Largest clustered candidates with no curated stretch "
            "(paste into the curation file to add one):[/dim]"
        )
        for cand in report.uncovered_candidates[:show_candidates]:
            console.print(
                f"[dim]# {cand.length_km:.1f} km, {cand.upstream_km:,.0f} km of channel "
                f"upstream[/dim]"
            )
            console.print(candidate_toml(cand), markup=False, highlight=False)

    if not report.lake_clipping:
        console.print(
            "[bold yellow]Lake outlines were not available: river lines were not clipped and "
            "mouths were not checked against a lake. Run again once the OHN waterbody layer "
            "answers.[/bold yellow]"
        )
    for stretch_id, metres in sorted(report.clipped_m.items()):
        console.print(f"[dim]{stretch_id}: {metres / 1000:.2f} km of line cut at the lake[/dim]")

    # Replacing stretches cleared their anchors, so this is not optional.
    _print_anchor_report(build_anchors(db, Path(curation), segments, lakes=lakes))
    _print_spot_report(_build_spots(db, Path(curation)))

    if report.failed:
        raise typer.Exit(1)


@app.command(name="build-anchors")
def build_anchors_cmd(
    curation: str = typer.Option(
        "data/curation/stretches_ca_on.toml",
        "--curation",
        help="Curation file the stretches came from.",
    ),
    cache_only: bool = typer.Option(
        False,
        "--cache-only",
        help="Read OpenStreetMap from the Overpass cache only. Stretches with nothing "
        "cached are reported as not fetched; they are not retried or given up on.",
    ),
    skip_spots: bool = typer.Option(
        False,
        "--skip-spots",
        help="Build anchors only; run build-spots separately to release network memory first.",
    ),
) -> None:
    """Rebuild the explore map's stretch anchors without rebuilding the stretches.

    Reads the stretches already stored by `build-stretches`, so run that first.
    Use this to pick up new OpenStreetMap data (the Overpass cache lasts 30 days)
    or after changing how anchors are derived.
    """
    import importlib
    from functools import partial
    from pathlib import Path

    from src.services.stretch_anchors import build_anchors
    from src.services.stretches import load_curation, resolve_lake_shapes

    fetch = None
    if cache_only:
        osm = importlib.import_module("src.ingest.global.osm")
        fetch = partial(osm.fetch_stream_corridor, cache_only=True)
    db = get_db()
    lakes = resolve_lake_shapes(load_curation(Path(curation)))
    if lakes is None:
        console.print(
            "[bold yellow]Lake outlines were not available: stored segment lines are "
            "unclipped and lake-mouth anchors from outlines are missing. Run again once the "
            "OHN waterbody layer answers.[/bold yellow]"
        )
    _print_anchor_report(build_anchors(db, Path(curation), fetch_corridor=fetch, lakes=lakes))
    # Spots are derived from the anchors just rebuilt.
    if not skip_spots:
        _print_spot_report(_build_spots(db, Path(curation)))


@app.command(name="coverage-check")
def coverage_check_cmd(
    jurisdiction: str = typer.Option("CA-ON", "--jurisdiction", "-j", help="ISO 3166-2 code."),
    focus: str = typer.Option("home", "--focus", help="Focus area named in the registry."),
    db: str = typer.Option("data/fishing.db", "--db", help="The build database to check."),
    registry: str = typer.Option(
        "", "--registry", help="Registry file. Default: data/coverage/references_<code>.toml."
    ),
    hosted_db: str = typer.Option(
        "", "--hosted-db", help="A copy of the hosted database, for deploy parity."
    ),
    api: str = typer.Option(
        "", "--api", help="Hosted API base URL: adds liveness and reads the host's tables."
    ),
    api_key: str = typer.Option(
        "", "--api-key", envvar="FISHBOT_API_KEY", help="Admin key for the host's probe endpoint."
    ),
    out_dir: str = typer.Option(
        "data/coverage/reports", "--out-dir", help="Where the JSON and markdown reports go."
    ),
) -> None:
    """Check the map against authoritative reference layers, for any region.

    Compares the build database with the registry's reference layers (dams so far),
    puts every miss on the cause ladder, and applies the ship gates. Without --api it
    checks the build file alone; run it before every reseed. With --hosted-db or --api
    it also compares the host. Writes JSON and markdown reports and exits 1 when a
    hard gate fails, 2 when the check itself could not run.
    """
    from pathlib import Path

    from src.services.coverage import (
        load_registry,
        registry_path,
        run_coverage_check,
        write_reports,
    )

    try:
        reg = load_registry(Path(registry) if registry else registry_path(jurisdiction))
        if reg.jurisdiction != jurisdiction:
            raise ValueError(
                f"registry is for {reg.jurisdiction}, but --jurisdiction is {jurisdiction}"
            )
        report = run_coverage_check(
            reg,
            focus,
            Path(db),
            hosted_db=Path(hosted_db) if hosted_db else None,
            api_url=api or None,
            api_key=api_key or None,
        )
    except Exception as exc:  # noqa: BLE001 - the check could not run; say why, exit 2
        console.print(f"[bold red]coverage-check could not run:[/bold red] {exc}")
        raise typer.Exit(2) from exc

    json_path, md_path = write_reports(report, Path(out_dir))
    _print_coverage_report(report)
    console.print(f"Reports: {md_path} and {json_path}")
    raise typer.Exit(report.exit_code)


def _print_coverage_report(report) -> None:
    table = Table(title=f"Coverage check: {report.jurisdiction}, focus {report.focus}")
    table.add_column("gate")
    table.add_column("kind")
    table.add_column("result")
    table.add_column("measured")
    for g in report.gates:
        if g.skipped:
            result = "[dim]skipped[/dim]"
        else:
            result = "[green]pass[/green]" if g.passed else "[bold red]FAIL[/bold red]"
        table.add_row(g.name, g.kind, result, g.measured)
    console.print(table)
    for c in report.classes:
        if c.unmeasured_reason:
            console.print(f"[yellow]{c.feature_class}: {c.unmeasured_reason}[/yellow]")
            continue
        recall = "n/a" if c.recall is None else f"{c.recall:.0%}"
        causes = ", ".join(f"{k} {v}" for k, v in sorted(c.by_cause.items()))
        console.print(
            f"{c.feature_class}: {c.matched} of {c.in_scope} in scope on the map ({recall}); "
            f"{c.out_of_scope} of {c.reference_total} reference features not near curated "
            f"water. ({causes})"
        )
    for note in report.notes:
        console.print(f"[yellow]{note}[/yellow]")
    if report.hard_failures:
        console.print("[bold red]Hard gate failed: do not ship this region or demo.[/bold red]")


@app.command(name="build-spots")
def build_spots_cmd(
    curation: str = typer.Option(
        "data/curation/stretches_ca_on.toml",
        "--curation",
        help="Curation file the stretches came from.",
    ),
) -> None:
    """Rebuild the explore map's spots from the stored stretch anchors.

    Spots are what the map shows: river mouths, where creeks join, below dams and
    public fishing spots. It reads the anchors `build-anchors` stored, so run that
    first; `build-stretches` and, by default, `build-anchors` run this at the end.
    Lake outlines and watercourses come through the API cache, so a warm build is offline.
    """
    from pathlib import Path

    _print_spot_report(_build_spots(get_db(), Path(curation)))


def _build_spots(db, curation_path):
    from src.services.spots import build_spots

    return build_spots(db, curation_path)


def _print_spot_report(report) -> None:
    table = Table(title=f"Map spots — {report.jurisdiction}")
    table.add_column("metric")
    table.add_column("value", justify="right")
    table.add_row("anchors read", str(report.anchors_in))
    table.add_row("spots", str(report.spots_total))
    for kind, n in sorted(report.by_kind.items()):
        table.add_row(f"  {kind}", str(n))
    for tier, n in sorted(report.by_tier.items()):
        table.add_row(f"  tier {tier}", str(n))
    for reason, n in sorted(report.held_back.items()):
        table.add_row(f"[dim]tier 3 (hidden by default): {reason}[/dim]", f"[dim]{n}[/dim]")
    for reason, n in sorted(report.dropped.items()):
        table.add_row(f"[dim]not kept: {reason}[/dim]", f"[dim]{n}[/dim]")
    for reason, n in sorted(report.title_fallbacks.items()):
        table.add_row(f"[yellow]generic title: {reason}[/yellow]", f"[yellow]{n}[/yellow]")
    for basis, n in sorted(report.titles_distinguished.items()):
        table.add_row(f"  repeated title told apart by {basis}", str(n))
    table.add_row("quiet water: areas read", str(report.quiet_water_areas))
    table.add_row("quiet water: reaches ranked", str(report.quiet_water_candidates))
    if report.quiet_water_cache_missing:
        table.add_row(
            "[yellow]quiet water: no score cache, none built[/yellow]",
            "[yellow]run `make compute-untapped`[/yellow]",
        )
    table.add_row("getting-there anchors", str(report.access_anchors))
    table.add_row("spots with no access nearby", str(report.spots_without_access))
    if report.spots_access_not_fetched:
        table.add_row(
            "[yellow]  of those, OpenStreetMap never fetched for their water[/yellow]",
            f"[yellow]{report.spots_access_not_fetched}[/yellow]",
        )
    table.add_row("water bodies", str(report.water_bodies_total))
    for wb_type, n in sorted(report.water_bodies_by_type.items()):
        table.add_row(f"  {wb_type}", str(n))
    for source, n in sorted(report.water_body_names.items()):
        table.add_row(f"  name from {source}", str(n))
    table.add_row("water bodies with no outline", str(report.water_bodies_without_geometry))
    table.add_row("lakes with an OHN outline", str(report.lakes_with_outline))
    if report.lakes_without_outline:
        table.add_row(
            "[yellow]lakes with no outline[/yellow]",
            f"[yellow]{report.lakes_without_outline}[/yellow]",
        )
    table.add_row("lakes with survey contours", str(report.lakes_with_survey_contours))
    table.add_row("bathymetry contours stored", str(report.bathymetry_contours_stored))
    if report.lakes_without_survey_contours:
        table.add_row(
            "  lakes with no survey contours",
            str(report.lakes_without_survey_contours),
        )
    table.add_row("shore structures fetched (OSM)", str(report.shore_structures_fetched))
    table.add_row("shoreline features", str(report.shoreline_features_total))
    for kind, n in sorted(report.shoreline_features_by_kind.items()):
        table.add_row(f"  {kind}", str(n))
    for reason, n in sorted(report.shoreline_features_dropped.items()):
        table.add_row(f"[dim]feature not kept: {reason}[/dim]", f"[dim]{n}[/dim]")
    table.add_row("spots linked to a water body", str(report.spots_linked))
    if report.spots_without_water_body:
        table.add_row(
            "[yellow]spots with no water body[/yellow]",
            f"[yellow]{report.spots_without_water_body}[/yellow]",
        )
    console.print(table)
    for step, n in sorted(report.upstream_failures.items()):
        lakes = ", ".join(report.upstream_failure_lakes.get(step, []))
        console.print(
            f"[yellow]upstream fetch failed, skipped: {step} x{n}[/yellow]"
            + (f" — {lakes}" if lakes else "")
        )
    if report.upstream_failures:
        console.print(
            "[yellow]The build finished without them. Run it again; only the failed fetches "
            "are retried.[/yellow]"
        )


def _print_anchor_report(report) -> None:
    table = Table(title=f"Stretch anchors — {report.jurisdiction}")
    table.add_column("metric")
    table.add_column("value", justify="right")
    table.add_row("stretches", str(report.stretches))
    table.add_row("anchors", str(report.anchors_total))
    for anchor_type, n in sorted(report.by_type.items()):
        table.add_row(f"  {anchor_type}", str(n))
    for reason, n in sorted(report.dropped.items()):
        table.add_row(f"[dim]not kept: {reason}[/dim]", f"[dim]{n}[/dim]")
    console.print(table)

    for issue in report.issues:
        console.print(f"[yellow]{issue.stretch_id}: {issue.kind}[/yellow] {issue.detail}")
    if report.osm_skipped:
        console.print(
            f"[bold red]Gave up on Overpass: {len(report.osm_skipped)} of {report.stretches} "
            "stretches were never tried because earlier ones kept failing. Dams and access "
            "points are missing there. Run the build again once Overpass answers.[/bold red]"
        )
    if report.osm_not_fetched:
        console.print(
            f"[yellow]{len(report.osm_not_fetched)} of {report.stretches} stretches have no "
            "OpenStreetMap data (their spots show getting-there as not fetched):[/yellow] "
            + ", ".join(report.osm_not_fetched)
        )
    if report.osm_empty_unconfirmed:
        console.print(
            f"[yellow]{len(report.osm_empty_unconfirmed)} of {report.stretches} stretches got an "
            "empty answer from Overpass that a second ask did not confirm (their cards say "
            "not checked, not none found; run the build again):[/yellow] "
            + ", ".join(report.osm_empty_unconfirmed)
        )
    if report.osm_confirmed_empty:
        console.print(
            f"{len(report.osm_confirmed_empty)} stretches have no dams or access points "
            "mapped, confirmed on a second ask: " + ", ".join(report.osm_confirmed_empty)
        )
    if report.stretches == 0:
        console.print(
            "[yellow]No stretches are stored — run `make build-stretches` first.[/yellow]"
        )


if __name__ == "__main__":
    app()
