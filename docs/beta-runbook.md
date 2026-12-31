# Beta runbook

For whoever runs the FishDex beta. Every command here was checked against the CLI
(`src/cli/main.py`) and API (`src/api/main.py`) on master. Nothing has been run against
the live Fly host: the hosted API was down and not verified end to end when this was
written. Steps marked **(unverified on host)** depend on it. Where output is described,
it comes from reading the code, not from a run.

## Conventions

- `APP` is the Fly app name (`fishdex-api-jason` unless `fly.toml` says otherwise).
- On the host, run CLI commands as
  `fly ssh console -a APP -C "python -m src.cli.main <command>"`. Below, `fishbot <command>`
  is shorthand for that. Locally, `uv run fishbot <command>` is the same program.
- The API listens on port 8080 inside the machine (`fly.toml`). Public URL: `https://APP.fly.dev`.
- Two kinds of credential. **Admin API key** (`FISHBOT_API_KEY`, sent as `X-Api-Key`) opens
  `/admin/dashboard`. **Admin bearer token** (from `fishbot token`, sent as
  `Authorization: Bearer ...`) opens `POST /admin/invite`. They are not interchangeable.
- Never put either credential, or any invite code or user export, in git.

## Invite a tester

1. Make an admin token if you do not hold a current one (it lasts 90 days):
   `fishbot token`. It prints `Bearer <token>`.
2. Make an invite code, either way:
   - CLI: `fishbot invite --note "Sam, bass club"`. Prints the code.
   - API: `curl -X POST https://APP.fly.dev/admin/invite -H "Authorization: Bearer TOKEN" -H "Content-Type: application/json" -d '{"note": "Sam, bass club"}'`
     returns `{"code": "...", "note": "..."}`. Admin role only (403 otherwise).
3. `GET /admin/invites` (same bearer token) lists every code; `GET /admin/users` lists accounts
   and total messages. **(unverified on host)**
4. Send the tester the code and the app address (the Vercel URL). One code makes one account.

If sign-up answers 503, the onboarding question set (`data/questionnaire/questions.json`) could
not be loaded; the API log names the error. Sign-up stays closed until it loads: there is no
account without the questionnaire.

### What to tell a tester

Plain text is fine. Cover:

- Open the app, tap Sign in, enter the invite code, pick a username (letters and numbers,
  2 to 20 characters), and answer the onboarding questions. All of them are required, and every one has a "Not sure" answer.
- This is a small private beta. Things will break. The Feedback button in the header goes
  straight to the operator; use it for anything odd.
- Their trips, catches, photos (GPS tags removed) and chat text are stored on the operator's
  server and sent to a model provider to answer coach questions. Only they and the operator
  can see them. They can ask for a copy or for deletion.
- There is a daily message limit (50 by default). When it runs out the app says to try tomorrow.
- Spots are for personal use. Do not share or post them.

Point them to `https://APP.fly.dev/privacy`, the privacy note served by the API, rather than
repeating the list. Read it yourself first: PLAN.md P6.3 still needs the captain's approval of its text.

## Weekly checks

Run once a week, same day as the backup check below.

1. `fishbot beta-status --api-url http://127.0.0.1:8080` **(unverified on host)**.
   The default URL is port 8000, which is wrong on Fly; pass 8080. It prints:
   readiness, each user with last-seen, sessions logged in 7 days, estimated model spend in
   7 days (and how many calls could not be priced), unread feedback, the last ingest run, and
   5xx log lines in the last day.
   - The 5xx line says "unavailable" on the host: logs go to stdout, not a file. Check with
     `fly logs -a APP` and look for `"status": 5xx` in `http_request` lines instead.
     Locally, pass `--log-file` (or set `FISHDEX_LOG_FILE`).
2. Read feedback: `curl -H "X-Api-Key: KEY" https://APP.fly.dev/admin/dashboard`.
   `unread_feedback` lists each message with username and page. Reply to testers yourself;
   there is no reply feature.
3. Readiness: `curl https://APP.fly.dev/health/ready` should say `"status": "ready"`.
4. Confirm last Sunday's off-site backup landed (see Backup and restore).
5. A user with no recent last-seen and unread feedback from them is worth a message.

## Cost watch and the daily cap

- The spend line in `beta-status` is an estimate from the `llm_usage` table, for the last 7
  days. Unpriced calls are counted separately and are not in the dollar figure. Compare it
  with your provider's billing page at least weekly.
- Two limits stop spend. Each user has their own daily limit (`daily_message_limit`, default 50).
  The server as a whole has `FISHBOT_DAILY_MODEL_CALLS`, unset by default (no server cap).
  Set it before inviting anyone: `fly secrets set -a APP FISHBOT_DAILY_MODEL_CALLS=300`.
  Setting a secret restarts the machine. The unit is a reservation unit, not one model call
  (see `deploy/README.md`).
- At the cap, requests that fit a user's own limit but not the server's get HTTP 503 and the
  message "FishBot has used its model budget for today. Try again tomorrow." A user over their
  own limit gets 429 instead. Neither charges anything further. The count resets by the
  server's local date.
- What to do when the server cap is hit:
  1. Read `beta-status` and the provider billing page to see whether it is real use or one
     account burning it (`GET /admin/users` shows total messages per account).
  2. If it is real use and you are happy with the spend, raise it for today with
     `fly secrets set -a APP FISHBOT_DAILY_MODEL_CALLS=<higher>`. If you are not, do nothing;
     it clears tomorrow.
  3. If one account is the cause, ask them first; if that fails, revoke their tokens (below).
- There is no CLI or API command to change one user's limit. It lives in
  `users.daily_message_limit` and would need a direct SQL update on the host; do that only
  with a backup in hand.

## Refresh the map data

Shared corpus and map tables are replaced from a seed database. Personal tables (users,
sessions, catches, pins, feedback) are never touched. The full procedure, including how to
rebuild `map_segments` first when `data/processed/map_data.json` changed, is in
[`deploy/README.md`](../deploy/README.md#refreshing-the-map-data-on-the-volume). Short form:

1. Take a backup first (below).
2. `fly ssh sftp shell -a APP`, then `put data/fishing.db /data/seed.db`.
3. `fishbot import-shared /data/seed.db`. It prints row counts before and after. It rolls back
   on any error and prints `Import failed; transaction rolled back`.
4. `curl https://APP.fly.dev/health/ready` must say `ready`.
5. Delete the seed from the volume when done: `fly ssh console -a APP -C "rm /data/seed.db"`.

Never upload a seed to `/data/fishing.db`; that overwrites every tester's data.
**(unverified on host)**

## Backup and restore

Full commands, the weekly script and cron line are in
[`deploy/README.md`](../deploy/README.md#backup-and-restore-p15). The routine:

- **Weekly:** the captain's machine runs `fishdex-backup` from cron (Sunday 03:00). Check its
  log (`~/Backups/fishdex-backup.log`) and that a new `~/Backups/fishdex/<stamp>.XXXXXX`
  folder holds `fishing.db` and `SHA256SUMS`. Keep at least four.
- **Fly snapshots:** keep scheduled volume snapshots on; `fly volumes snapshots list VOLUME_ID -a APP`
  should show recent ones.
- **Before anything risky** (a map refresh, a delete, a deploy that migrates): run the backup
  script by hand first.
- **People's data only:** `fishbot export-users --out FILE` writes every personal table into a
  new private SQLite file. It is not a full backup (no shared tables, no photos, no triggers).
- **Restore:** follow "For actual recovery" in `deploy/README.md`: stop the production machine,
  keep the original volume, copy the verified backup onto a fresh volume, match the app
  revision to the backup, check `/health/ready`, then resume traffic.

The restore drill on a fresh Fly volume has **not been done** (the deploy README says it is
pending). Do not trust the restore path until it has been run once and dated there.

## When readiness fails

`GET /health/ready` returns 503 with `status: not_ready` and a `checks` object. Fly uses it
for health, so a failing check can mean Fly stops routing to the machine. Find the check that
is `false`:

| Check | Likely cause | Fix |
|---|---|---|
| `db_opens` | Volume not mounted, wrong `DATA_DIR`, disk full | `fly status -a APP`, `fly volumes list -a APP`, `fly ssh console -a APP -C "df -h /data"` |
| `schema_version` | Deployed code is newer or older than the database | `fishbot migrate`, then recheck. If the code is older than the database, redeploy the newer code |
| `map_artifact_consistent`, `map_row_floors` | `map_segments` is empty or its count differs from `data/processed/map_data.json` | Reseed (Refresh the map data, plus the rebuild step in `deploy/README.md`) |
| `spots_row_floor`, `water_bodies_row_floor`, `species_ranges_row_floor`, `stream_segments_row_floor` | No rows for the served jurisdiction (`served_jurisdiction` in the response) | Reseed from a seed that has them |

`GET /health/live` answers `{"status":"ok"}` whenever the process is up, whatever the data
state; use it to tell "process down" from "data wrong". Then `fly logs -a APP` for the
cause. If the process will not start, `fly machine restart -a APP MACHINE_ID` once; if it
fails again, stop and restore (above) rather than editing the database by hand.
**(unverified on host)**

## Revoke a token

- **One user, everywhere:** `fishbot revoke-tokens --user USERNAME`. Deletes every session
  token that account holds and prints how many. Their next request answers 401 and the app
  returns to the connect screen. Their account and data stay.
- **A tester signing themselves out** does it in the app (`POST /auth/logout`). There is no
  admin route that revokes by token; use the CLI.
- **Your own admin token:** `fishbot revoke-tokens --user <admin username>` kills it, then
  `fishbot token` mints a new one. If `FISHBOT_API_KEY` leaks, change it with
  `fly secrets set -a APP FISHBOT_API_KEY=<new>`.
- Revoking does not stop that person signing up again with a new invite code. Do not issue one.

## Delete a user

Do this when a tester asks, or after you remove them from the beta.

1. Back up first (run the weekly script by hand).
2. If they want a copy of their data: `fishbot export-user USERNAME --out /data/USERNAME.json`
   (owner-only file, JSON of profile, sessions, stops, catches, pins and chat). Fetch it with
   `fly ssh sftp get -a APP /data/USERNAME.json ./USERNAME.json`, send it to them privately,
   then `fly ssh console -a APP -C "rm /data/USERNAME.json"`.
3. Preview: `fishbot delete-user USERNAME --dry-run`. Prints rows per table and the photo count.
4. Delete: `fishbot delete-user USERNAME`. Removes every personal row for the account and the
   photo files they uploaded, and cannot be undone. Rows go in one transaction; photo files are
   removed after it commits.
5. Tell them it is done. Old off-site backups still hold their data until they age out of the
   four-copy window; say so if they ask.

The username is matched without regard to case. Shared map and species data is not touched.
**(unverified on host)**

## Not yet verified

- Every `fly ...` command and every output described above, on the live host.
- The restore drill on a fresh Fly volume.
- The plan's acceptance line for this runbook: someone other than its author following it
  end to end on the live host without asking a question. Left for when the host is back.
