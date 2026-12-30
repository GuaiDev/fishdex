# Hosting FishDex

Two pieces: the static app on **Vercel**, the FastAPI backend on **Fly.io** with the SQLite
database on a persistent volume. Visitors with no token get a read-only demo (the `/map/spots*` and `/map/sections*`
routes, limited to tier 1 spots in a capped area; no coach, no writes). Everything else needs a token
or invite code. Set `FISHBOT_PUBLIC_DEMO=0` (e.g. in `fly.toml` env) to close the demo.

## What goes where

| Piece | Host | Config |
|---|---|---|
| `app/` + what it loads from `design/lavish/` | Vercel | `vercel.json`, `scripts/build_vercel.sh` |
| API (`src/`, `prompts/`, `data/processed`, `data/curation`, `data/registry`) | Fly.io image | `Dockerfile`, `fly.toml`, `deploy/entrypoint.sh` |
| `fishing.db`, catch photos, live-call cache | Fly volume `/data` (`DATA_DIR`) | `fly.toml` `[mounts]` |

The Vercel build copies `app/` and the Leaflet and font files under `design/lavish/map-assets/vendor/` into `dist/` and writes `dist/app/config.js`
with the API address (`FISHDEX_API_URL`, default `https://fishdex-api-jason.fly.dev`). The app uses that
as its default; the connect dialog still overrides it. `?api=` is accepted only for localhost or that same origin (see `app/README.md`).

`vercel.json` sets `"framework": null` on purpose. The repo has a FastAPI backend at its root, so
without it Vercel auto-detects FastAPI and tries to build the Python app, and the deploy fails. This
project is a static build (`buildCommand` + `outputDirectory`).

## Data: seed vs re-ingest

`data/` is about 1.8 GB locally, but most of it never needs to reach the host.

- **Baked into the image from git (small):** `data/processed` parquets, models and map JSON,
  `data/curation`, `data/registry`, `data/species_images` CSVs.
- **Shared seed imported onto the volume:** copy `data/fishing.db` to `/data/seed.db`,
  then run `fishbot import-shared /data/seed.db`. Corpus and map tables are replaced
  in one transaction; personal tables (including users, sessions, pins and catches)
  are preserved. Never upload a replacement over `/data/fishing.db`. The target
  schema is initialized by deployment; migrate both databases before importing.
- **Re-ingested or refetched on demand (do not upload):** `data/cache/` (API response cache,
  rebuilt as the app calls out; it lives on the volume so it survives restarts) and `data/raw/`
  (source downloads, only needed to re-run ingest).

## Captain checklist

1. Install the CLIs: `curl -L https://fly.io/install.sh | sh` and `npm i -g vercel`.
2. `fly auth login`
3. From the repo root: `fly launch --no-deploy --copy-config --name fishdex-api-jason` (change the name
   in `fly.toml` if taken; keep it as `app =`).
4. `fly volumes create fishdex_data --size 3 --region yyz`
5. Set secrets (you pick the values; use `python -c "import secrets; print(secrets.token_urlsafe(32))"`
   for the key): `fly secrets set ANTHROPIC_API_KEY=... FISHBOT_API_KEY=...`
6. `fly deploy`
7. Copy the shared seed with `fly ssh sftp shell` → `put data/fishing.db /data/seed.db`.
   Import with `fly ssh console -C "python -m src.cli.main import-shared /data/seed.db"`.
   Review the printed before/after row counts. The import leaves personal tables intact
   and rolls back on any failure. Never put a seed at `/data/fishing.db`.
8. Check `https://<app>.fly.dev/health/live` returns `{"status":"ok"}` and
   `https://<app>.fly.dev/health/ready` returns `{"status":"ready", ...}`.
9. Make your token on the host: `fly ssh console -C "python -m src.cli.main token"`.
   For friends, create invite codes with `POST /admin/invite` using that token. Sign-up
   requires the onboarding questionnaire and answers 503 while the question set is only
   stand-ins (PLAN.md DL-25); `FISHBOT_ALLOW_STAND_IN_QUESTIONS=1` is for local use only.
10. `vercel login`, then from the repo root `vercel link` and `vercel --prod`. In the Vercel
    project settings set `FISHDEX_API_URL=https://<app>.fly.dev` before the deploy if the Fly name
    differs from `fishdex-api-jason`.
11. Put the final Vercel address in `fly.toml` `FISHBOT_CORS_ORIGINS` (default
    `https://fishdex-red.vercel.app`) and `fly deploy` again. Until it matches, browsers block the app
    from calling the API.

12. Open the Vercel URL: it should load the demo with no sign-in. Click "Sign in", paste the token, and try the map and the coach.

Optional spend switch: set `FISHBOT_DAILY_MODEL_CALLS` to a positive integer (for example
`fly secrets set FISHBOT_DAILY_MODEL_CALLS=300`) to cap the server-wide daily budget in
[reservation units](../README.md#running-locally-and-hosting), rather than individual
model calls. A request that fits its account budget but exceeds the remaining server budget
returns 503 without charging the account. Unset, invalid, zero, or negative values disable
the server-wide cap; the account budget still applies.

## Health checks and request logs

`GET /health/live` reports process liveness without checking data. Fly uses
`GET /health/ready`, which returns 200 with `status: ready` only when the database
opens, its schema version matches the application, the map checks below pass, and Ontario has at least one row in each of `spots`,
`water_bodies`, `species_ranges` and `stream_segments`.
Otherwise it returns 503 with `status: not_ready` and individual `checks` results.
The legacy `/health` endpoint remains available but does not verify readiness.

API request logs are JSON on stdout, including when started with `fishbot serve`.
Each `http_request` record includes `request_id`, `route`, `status`, `latency_ms`,
and `user_hash` (a truncated SHA-256 of the authenticated user ID, or null).
Requests reaching the observability middleware receive an `X-Request-ID` response
header: a supplied nonempty ASCII value using only characters `!` through `~`
and at most 128 characters is
reused after trimming whitespace; otherwise the API generates a UUID.

## Refreshing the map data on the volume

Readiness reports the baked artifact's SHA-256 as `map_artifact_digest`.
The `map_artifact_consistent` check requires a nonempty `map_segments` table with
exactly the artifact's declared segment count. It does not detect changed contents
in a same-count artifact. Handle those changes by reseeding the database using
the procedure below, with map segments rebuilt from the new artifact. The digest
identifies the baked file, not the loaded database contents.

Before uploading a seed for a changed `data/processed/map_data.json`, rebuild its
`map_segments` from the matching artifact locally. Stop any local API using the
seed and back it up first. Clear only the local seed's map segments:

```sh
uv run python -c 'from src.storage.database import get_db; db = get_db(); db.execute("DELETE FROM map_segments"); db.conn.commit(); db.conn.close()'
```

Start the local API once to populate the empty table from the artifact, then stop it.
Deploy the matching artifact and repeat step 7: upload to `/data/seed.db` and run
`import-shared`. Confirm `/health/ready` succeeds. Same-count content changes also
require an import: the artifact digest identifies the baked file, not loaded rows.

After `make build-anchors` rebuilds the anchors and spots locally (live OpenStreetMap,
slow and cached afterwards), repeat step 7 with that seed. Check with
`GET /map/spots?tier=3&kind=below_dam` that the new below-dam spots are present. The
public demo only serves tier 1 spots; tier 2 or 3 requires sign-in.

## Backup and restore (P1.5)

### Personal-table export

```sh
umask 077
DATA_DIR=/path/to/data uv run fishbot export-users --out /private/backups/users-2026-12-27.db
```

This is an operator backup of **all accounts**, separate from the single-account
`export-user <username>` JSON export. The output is a new SQLite database (mode
0600); an existing file or symlink is refused. It uses `TABLE_OWNERSHIP`'s personal
allowlist, including account credentials, sessions, catches, pins, feedback,
questionnaire answers, derived personal caches, ledgers and migration records.
Shared corpus/map tables and unknown tables are excluded; shared-table entries in
`sqlite_sequence` are excluded too. A single read transaction includes committed
WAL data without migrating or changing the source. Keep exports private and off git.
Photo references are included; photo files are separate. Table definitions and
explicit indexes are included, but application triggers are not. This is a data
recovery artifact, not a standalone API database: shared tables must be rebuilt or
reseeded, and the application schema/triggers must be installed before serving it.
Use the full database backup below for routine disaster recovery.

### Weekly off-site database copy

Run this on the captain's machine, after `fly auth login`. Replace `MACHINE_ID`
with the single production machine from `fly machine list -a fishdex-api-jason`.
Install this script at `$HOME/.local/bin/fishdex-backup` and `chmod 700` it. The
captain's disk must be private/encrypted and have room for retained weekly copies.
Set PATH to the installed Fly and Python locations; cron does not load shell setup.

```sh
#!/bin/sh
set -eu
umask 077
PATH="$HOME/.fly/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
export PATH
app=fishdex-api-jason
machine=MACHINE_ID
stamp=$(date -u +%Y%m%dT%H%M%SZ)
root="$HOME/Backups/fishdex"
mkdir -p "$root"
copy=$(mktemp -d "$root/$stamp.XXXXXX")
remote="/data/offsite-$stamp.db"
# SQLite's backup API includes committed WAL rows. Never SFTP the live main file
# alone: it can omit recent writes or change halfway through the transfer.
fly ssh console -a "$app" --machine "$machine" -C "python -c 'import os,sqlite3; os.umask(0o077); s=sqlite3.connect(\"file:/data/fishing.db?mode=ro\",uri=True); d=sqlite3.connect(\"$remote\"); s.backup(d); d.close(); s.close()'"
fly ssh sftp get -a "$app" --machine "$machine" "$remote" "$copy/fishing.db"
python3 - "$copy/fishing.db" <<'PY'
import sqlite3, sys
with sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True) as db:
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    for table in ("users", "sessions", "stops", "catches", "pins"):
        print(table, db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
PY
(cd "$copy" && sha256sum fishing.db > SHA256SUMS)
fly ssh console -a "$app" --machine "$machine" -C "rm $remote"
printf 'Backup verified: %s\n' "$copy"
```

Install this cron line (Sunday 03:00 in the captain's machine's local timezone):

```cron
0 3 * * 0 "$HOME/.local/bin/fishdex-backup" >> "$HOME/Backups/fishdex-backup.log" 2>&1
```

Create `$HOME/Backups` before enabling cron, run the script manually once, and
check its log weekly. A failed transfer/check exits nonzero and leaves its remote
staging file for diagnosis; only a verified download gets `SHA256SUMS`. Keep at
least four verified weekly copies and review disk use. These copies cover the
database, not `/data/photos`; take a private photo copy separately if photo-file
recovery off Fly is required (`fly ssh sftp get -a fishdex-api-jason --machine
MACHINE_ID --recursive /data/photos /private/new-photo-backup`). The destination
must not already exist. Volume snapshots include the entire volume.

### Keep Fly volume snapshots enabled

Use the volume **ID** (`vol_...`), not its `fishdex_data` name. The captain runs:

```sh
fly volumes list -a fishdex-api-jason
fly volumes update VOLUME_ID -a fishdex-api-jason --scheduled-snapshots=true --snapshot-retention 7
fly volumes show VOLUME_ID -a fishdex-api-jason
fly volumes snapshots list VOLUME_ID -a fishdex-api-jason
```

Check that scheduled snapshots are enabled and recent snapshots exist. This work
has not changed or verified the hosted setting. See Fly's [snapshot settings](https://docs.fly.io/flyctl/cmd/fly_volumes_update)
and [SFTP download reference](https://docs.fly.io/flyctl/cmd/fly_ssh_sftp_get).

### Restore drill and record

2026-12-27: **local restore drill passed** onto a fresh temporary directory, using
synthetic accounts and SQLite's online backup API. The test compares the complete
restored SQL dump to the source, checks database integrity and verifies catch and
pin counts. The personal export test also verifies every allowlisted table and
exclusion of shared/unknown tables. Exact local commands, from the repository root:

```sh
uv run pytest tests/test_operator_user_tools.py::test_full_database_restore_drill tests/test_operator_user_tools.py::test_export_users_personal_only_and_restorable tests/test_operator_user_tools.py::test_export_users_reads_committed_wal_and_cleans_failure -v
```

On NixOS, prefix the command with `LD_LIBRARY_PATH` pointing at the installed GCC
runtime and zlib `lib` directories, as required by the test suite's Shapely import.

**Fresh Fly volume drill: pending captain execution.** No Fly/SSH command was run
for this change. P1.5 and the beta restore gate stay open until the captain runs
this drill and appends a dated `restore drill passed (fresh Fly volume)` line with
the volume ID, backup timestamp, integrity result and recovered row counts.

Use a separate temporary Fly app with a Python-only machine and no public
services. This avoids starting a second API against copied credentials or writing
to the production volume. Commands below create billable temporary resources;
replace `YOUR_ORG`, the unique app name, backup path and `RESTORE_VOLUME_ID`.
Run outside the repository so the production `fly.toml` is not loaded.

```sh
mkdir -p /tmp/fishdex-restore-drill
cd /tmp/fishdex-restore-drill
backup="$HOME/Backups/fishdex/VERIFIED_BACKUP_DIRECTORY"
(cd "$backup" && sha256sum -c SHA256SUMS)
restore_app=fishdex-restore-UNIQUE_NAME
fly apps create "$restore_app" --org YOUR_ORG
fly volumes create restore_data -a "$restore_app" --region yyz --size 3
fly machine run python:3.11-slim sleep infinity -a "$restore_app" --region yyz --volume RESTORE_VOLUME_ID:/data
fly ssh sftp put -a "$restore_app" "$backup/fishing.db" /data/fishing.db
fly ssh console -a "$restore_app" -C "python -c 'import sqlite3; d=sqlite3.connect(\"file:/data/fishing.db?mode=ro\",uri=True); assert d.execute(\"PRAGMA integrity_check\").fetchall()==[(\"ok\",)]; print({t:d.execute(\"SELECT COUNT(*) FROM \"+t).fetchone()[0] for t in (\"users\",\"sessions\",\"stops\",\"catches\",\"pins\")}); d.close()'"
fly ssh sftp get -a "$restore_app" /data/fishing.db ./restored.db
cmp "$backup/fishing.db" ./restored.db
```

Compare the printed counts with the same query on the verified off-site backup;
`cmp` must also exit zero. Record the result/date before deleting the drill's
resources. After confirming the app name is the temporary restore app, clean up:

```sh
fly apps destroy "$restore_app"
```

For actual recovery, keep the production machine stopped while replacing its
database; preserve its original volume, use the tested fresh-volume copy, match
the application revision to the backup and verify readiness before resuming
traffic. Restore photos from a volume snapshot or separate photo backup. Never
copy a database over an active API's files or discard the original WAL files.

## Running the beta

Day-to-day operator steps (invite, weekly checks, cost cap, revoke, delete user) are in
[`docs/beta-runbook.md`](../docs/beta-runbook.md).

## Notes

- The machine is always on (`min_machines_running = 1`) with 2 GB of memory, so there is no
  cold start. This costs more than a machine that sleeps: a shared-cpu-1x with 2 GB runs
  about $10 to $12 a month by our estimate (not checked against current Fly pricing; see
  https://fly.io/docs/about/pricing/ for the real number). Set `min_machines_running = 0`
  to let an idle API sleep again; the first request then takes a few seconds.
- SQLite means one machine only. Do not scale to more than one.
- For [ingest behavior and local commands](../README.md#setting-fishbot_api_key-locally),
  see the README. Run regional refreshes on the host with
  `fly ssh console -C "python -m src.cli.main weekly-ingest"`; use
  `fly ssh console -C "python -m src.cli.main ingest"` for source ingestion.
- Keep scheduled volume snapshots enabled and take the weekly off-site database copy above.
