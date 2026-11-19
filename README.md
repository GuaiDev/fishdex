# Fishdex

A personal fishing exploration AI assistant. Built for anglers who want to find small streams and microhabitats — including microfishing targets like darters, dace and madtoms — instead of only popular gamefish spots.

## What it does

Fishdex answers fishing questions from a local corpus of integrated public datasets, using Claude to reason over retrieved records. It runs as a CLI chat bot and as a FastAPI service.

(The repository, Python package and CLI command are still named `fishbot`.)

**For beta testers.** FishDex is being prepared for a small invite-only beta: Ontario only, no open sign-up, with authenticated features limited to invited testers. The client you use is the plain static app in `app/`, served from Vercel; the API runs on Fly.io. Sign in with the invite code the operator gave you. Your pins, trips and catches stay personal — there is no sharing.

## The thesis

Most fishing apps take one of two shapes. Either they rank the popular spots better than the last app did, or they hand you a model's confidence score — 87% — and ask you to trust it. Both fail the same way for the angler who wants to find water nobody has written about.

Fishdex is built on a different bet about what AI is *for* here.

**The AI does not predict where fish are. It retrieves what is actually recorded, and reasons over that.** This is not a hedge — it is the whole design. A model that outputs a suitability score is compressing a corpus of specific, checkable facts into one opaque number. That number is worse than the facts it replaced: you cannot verify it, you cannot learn from it, and you cannot tell the difference between "this water is poor" and "nobody has ever looked here".

This project tested the alternative honestly. A species distribution model was built, evaluated, and **retired** at 0.51–0.61 AUC — barely better than random. The failure was instructive: the generalist species with enough training data live nearly everywhere, and the specialists this app exists to serve never clear the threshold. The replacement is not a better model. It is no model, and a retrieval layer instead.

### What that buys the person using it

**You can check its work.** Every claim carries structured provenance — a record with its source and date, a web result marked unverified, or an inference with no source at all. These render differently, always. When the app says a species is in a creek, you can see it came from an iNaturalist observation dated last June. A score cannot do that, and the stakes are concrete: acting on a fabricated claim means a 45-minute drive to water that never held the fish.

**It tells you what it does not know, and why.** "No data" is not an acceptable answer, so it is never given. Nothing recorded within the radius; you have never fished here; the web search came back empty; this source does not cover this area; we hold records here but this field is unpopulated; the live lookup failed just now; we measured it and the number would not change your plan; we hold it and are deliberately withholding it on conservation grounds — eight different statements with eight different remedies. Knowing *which* gap you are looking at is what makes a gap actionable.

**It works for the species nobody else covers.** Because nothing depends on a per-species trained model, a darter, a madtom and a smallmouth are all first-class. The long tail is not a rounding error here; it is the point.

**It adapts to you from what you do, not what you configure.** There is no profile screen asking you to pick target species or a skill level. What you care about, how experienced you are, and what counts as a useful insight are all derived from your logged trips — including the blanks, which are half the signal and the hardest thing to get people to record. Telling an angler who logs madtoms on a tanago hook something obvious, confidently, destroys credibility. So the register is calibrated from demonstrated expertise, and claims about *your* patterns wait until there is a comparison set to support them.

**It biases toward discovery.** Rankings reward water that is under-reported, structurally interesting and reachable — not water that is already popular. Finding the places nobody ranked is the product.

### The data principle underneath

**Fish presence and angler pressure are different signals**, and collapsing them is how the ranking goes wrong. High report density usually means popular water, not abundant fish. Low density often means nobody has looked. Habitat features and systematic survey data are stronger evidence than catch reports — and water chemistry is a constraint, never a confirmation: it can rule a species out of a reach, but passing it only means the water is habitable, not occupied.

One more rule the whole layer obeys: **a value only ships with its "so what"**. Raw numbers travel with their plain-language meaning, and if a number has no honest meaning for an angler, it is not surfaced. A mid-range pH is reported as measured-but-unremarkable rather than dressed up as insight.

### Data sources integrated

| Source | What it provides | Scope |
|--------|-----------------|-------|
| [iNaturalist](https://www.inaturalist.org) | Species observations (citizen science) | Global |
| [GBIF](https://www.gbif.org) | Species occurrence records (museum + survey aggregates) | Global |
| [Open-Meteo](https://open-meteo.com) | Weather forecasts + barometric pressure trends | Global |
| [Water Survey of Canada](https://wateroffice.ec.gc.ca) | Real-time and historical stream gauge data | Canada |
| [OpenStreetMap](https://www.openstreetmap.org) | Water features, access points, parking, portage routes | Global |
| [eBird](https://ebird.org) | Piscivore observations as a biological proxy | Global |
| DFO stream temperature | Thermal regime classification by station | Canada |
| [MNRF Fish Stocking](https://www.ontario.ca/data/fish-stocking-summary) | Stocking history with species, life stage, density | Ontario |
| [MNRF/NatureServe Species Ranges](https://www.ontario.ca/page/species-risk-ontario) | Native range polygons + Species at Risk status | Ontario |
| [Ontario Hydro Network](https://geohub.lio.gov.on.ca) | Stream segments + connectivity graph, barriers | Ontario |
| [PWQMN](https://data.ontario.ca/dataset/provincial-stream-water-quality-monitoring-network) | Dissolved oxygen, pH, temperature, conductivity | Ontario |
| [CABIN](https://www.canada.ca/en/environment-climate-change/services/river-monitoring.html) | Benthic macroinvertebrate community (EPT) | Ontario |
| Ontario surficial geology (MRD 128) | Substrate class per reach | Ontario |
| MNRF regulations | Fisheries Management Zone rules | Ontario |
| Crown land + provincial parks | Public access boundaries | Ontario |

Water chemistry is used as a **constraint, never a confirmation**: readings can rule a species out of a reach, but passing them only means the water is habitable, not occupied.

### Conservation features

- **Species at Risk flagging** — SAR-listed species surface a conservation note wherever they are mentioned. Targeting them is not suggested.
- **Wild vs. stocked distinction** — stocked fish are planted where trucks can reach, not where habitat is best. Stocking records are kept separate from presence evidence.
- **Obscured observations handled honestly** — iNaturalist geoprivacy fuzzes coordinates to ~22 km. Those records are neither discarded nor treated as precise; they contribute soft evidence across the obscuration radius.
- **Presence vs. pressure** — tracked as separate signals, never collapsed into one score.
- **Indigenous/First Nations waters** — flagged as a separate jurisdiction. The bot does not predict within them.

## Current status

**Phase 1 (data layer) is complete.** All ingestion adapters are built and verified — 19 sub-phases covering observations, hydrology, water chemistry, benthic health, substrate, thermal regime, regulations and access.

**Phase 2 is in progress.** The SDM retirement described above landed here; what replaced it is the central context layer:

- `describe(place)` — everything known about one stretch of water, in slices (records, water, structure, access, conditions, personal history), each field carrying provenance and an empty-reason
- `explore(area)` — ranks water you haven't fished by observation scarcity, structure, access and remoteness, with **no habitat-quality term**. A plausibility gate rules segments out on affirmative evidence — a mapped ditch, a measured hypoxic reading — but never ranks them up
- `user_layer(user)` — patterns, demonstrated expertise and known gaps, derived from logged activity

Everything that reaches the model now goes through it, and a single renderer turns context into text — so a source or an empty-reason cannot be dropped by one call site formatting its own prompt. The records lookup escalates in Python: local corpus, then a live web search tagged unverified, then an honest empty with a specific reason.

The agent's tool surface shrank from 32 tools to 14 as a result. `describe_place` absorbed fourteen per-dataset lookups that each answered a fragment of the same question. Two tools were deleted rather than migrated: one generated gear advice with no source, and one returned corpus trivia.

The model training code survives as a research tool, off the request path.

Also in Phase 2: accessibility scoring, untapped-potential ranking, spot discovery, and a satellite-imagery screening pass.

### Known limitations

Documented honestly rather than papered over — see `CLAUDE.md` for the full list:

- Access scores are only meaningful within ~55 km of home, where OSM access data was ingested. Beyond that, `explore()` rankings collapse into large ties, and the response reports how many candidates tied rather than presenting an arbitrary top ten as "best".
- `stream_order` is unpopulated on all ingested OHN segments — an adapter gap, reported as such rather than as missing data.
- Conservation Authority fish community data (the strongest unbiased ground truth) is not publicly available; MNRF's Broadscale Monitoring records live in an internal database with no public API.
- Non-Ontario jurisdictions (BC, AB, QC, national) are stubbed and frozen.

## Tech stack

- **Python 3.11+** with `uv` for dependency management
- **[Anthropic Claude API](https://www.anthropic.com)** — `claude-sonnet-4-6` default, with a router that sends classification and extraction to cheaper models
- **SQLite** via `sqlite-utils` for local storage
- **Pydantic v2** for all data models
- **FastAPI** for the API
- **Typer** for the CLI
- **pytest** + **ruff**

## How to run

```bash
# Install dependencies
uv sync

# Start the chat bot. With more than one user in the database, name whose
# data it is: `uv run python -m src.cli.main run --user <username>`
# (or set FISHBOT_USER). It never guesses between users.
make run

# Serve the API locally on http://localhost:8000
make serve

# Serve the web app on http://localhost:8765/app/ - see app/README.md for screens and usage
make app

# Run all ingestion adapters around home
make ingest

# Refresh every area the jurisdiction plugins schedule (the weekly ingest)
make weekly-ingest

# Rebuild the explore map's named fishing stretches from data/curation/,
# then each stretch's anchors and spots
make build-stretches

# Refresh anchors and spots without rebuilding stretches
make build-anchors
# Cached OpenStreetMap variant (anchors only). Stretches with
# nothing cached are reported as "not cached". Do one live run after any change to
# the corridor query, since that changes every cache key.
uv run python -m src.cli.main build-anchors --cache-only --skip-spots

# Rebuild spots from stored anchors (fetch/cache details: docs/spots-api.md)
make build-spots

# Run tests
make test

# Lint / format
make lint
make format
```

The three map-build Make targets above use a per-job systemd memory cap when
`systemd-run` is on `PATH`: `MemoryMax` defaults to `4G`, with swap disabled.
Override it with, for example, `make build-stretches BUILD_MEM_MAX=6G`.
Exceeding the cap kills the job. When `systemd-run` is absent, the commands run
without a cap; when it is present but cannot start the user scope, the build fails.
Direct CLI invocations bypass this Make wrapper.

`make build-anchors` runs anchors with `--skip-spots`, then starts spots in a
separate process only after anchors succeed, releasing network memory between
the two. Direct CLI `build-anchors` still builds spots by default; use
`--skip-spots` to defer them to a separate `build-spots` invocation.

Home and jurisdiction are stored per user in the database. On migration, an existing
`data/user_profile.json` seeds user 1 only; a missing or unreadable file seeds nothing.
Stored home and jurisdiction take precedence in chat and watercourse name ranking,
including a jurisdiction saved without home coordinates. Other users never inherit
user 1's home; without a stored jurisdiction, chat defaults to CA-ON.

The single-user CLI commands use user 1: `uv run python -m src.cli.main profile`
views and edits their home and jurisdiction in the database, `log` defaults to their
stored jurisdiction, and `make ingest` uses their stored home unless coordinates are
supplied explicitly. When user 1 has no stored home or
jurisdiction, `log`, `ingest`, chat and name ranking all fall back to the JSON file. Other profile preferences
remain in the JSON file, which the CLI profile editor still saves.

Operator account tools (any username): `uv run python -m src.cli.main export-user <username> --out <file>` writes the user's account data as JSON (file mode 0600); the export sections are defined by `EXPORT_SECTIONS` in [`src/storage/ownership.py`](src/storage/ownership.py). `delete-user <username> [--dry-run]` removes every personal row and the user's photo files; `--dry-run` only reports what would go. Deleting an admin account is allowed.

`uv run fishbot exposures --user <username>` prints shown and visited counts from
the exposure log, with visits matched within 300 m. Counts are item appearances,
so showing the same place again counts again. Chat logs resolved `describe_place`
segment IDs, curated spot IDs found in tool results, and matched `explore_water`
candidates; unresolved places and empty lists add no row. Map and Today logging
are described in the [Spots API](docs/spots-api.md#get-mapspots) and
[Today API](docs/pin-match-api.md#today-get-pinstodaysortmatchdistancelast_visitedfavouriteslatlng).
There is no exposure UI; matching is implemented in
[`src/storage/exposures.py`](src/storage/exposures.py).

Requires a `.env` file with:

```
ANTHROPIC_API_KEY=your_key_here
```

Optional keys unlock individual adapters and features:

| Key | Used by |
|---|---|
| `EBIRD_API_KEY` | eBird piscivore observations |
| `MAPBOX_TOKEN` | Satellite imagery links and map rendering |
| `YOUTUBE_API_KEY` | YouTube transcript ingestion |
| `DATASTREAM_API_KEY` | DataStream water quality |
| `FISHBOT_API_KEY` | Web API authentication — **required** for admin endpoints (see below) |

See [.env.example](.env.example) for model override configuration and basic setup;
the optional keys above are read by code but are not all listed there.

`uv run python -m src.cli.main usage --days 7` shows daily model calls, tokens,
and estimated USD, plus a caller breakdown. It reads the `llm_usage` ledger,
which records gateway calls from migration 28 onward; historical `api_usage`
rows are not included. Estimates are stored at call time using
[`src/llm/pricing.py`](src/llm/pricing.py), including prompt caching and web searches.
An unknown estimate appears as `unknown`; `Unpriced` counts calls without an
estimate, and a mixed group's amount covers only its priced calls. These are
budget estimates; Anthropic's console remains the billing authority.

### Setting `FISHBOT_API_KEY` locally

The API's admin endpoints (`POST /admin/token`, `/admin/dashboard`, `/ingest`, `/ingest/data`, and so on) are protected by `FISHBOT_API_KEY`. If it is unset or empty they refuse every request with HTTP 503 rather than letting anyone in; a wrong or missing `X-Api-Key` header gets 401. So set it before `make serve`: add a line such as `FISHBOT_API_KEY=pick-any-long-random-string` to `.env` (generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`), or export it in your shell.

Server-side ingest routes permanently refuse requests with HTTP 410 and CLI directions after API key authentication. Run regional refreshes with `make weekly-ingest` and source ingestion with `make ingest`; both run in a separate CLI process.

### Running locally and hosting

`make serve` runs the FastAPI backend on `127.0.0.1:8000` against the local database at `data/fishing.db`; set `DATA_DIR` to keep the database and catch photos somewhere else. `SERVE_HOST=0.0.0.0 make serve` makes it reachable from a phone on the same network; browsers are then only allowed from loopback origins unless `FISHBOT_CORS_ORIGINS` is set. `/docs` and `/openapi.json` are off unless `FISHBOT_ENABLE_DOCS=1`.

`POST /chat` takes `message`, optional `conversation_history` (a list of `role`/`content`
objects), and optional `session_id`. Responses include a server-issued `session_id`; send
it back to resume the same account’s session. Unknown IDs or IDs owned by another account
start a new session with a fresh ID. Only non-empty plain-text user and assistant history
turns survive; malformed turns are dropped, older turns are removed, long history content
is truncated, and leading assistant turns are dropped. Invalid or overlong current messages,
trip text, or `catches_json` fields return 400. Oversized bodies on `/chat`, `/log-trip`, and
`/log-trip/photo` return 413; photo submissions also have a per-trip photo count cap.
The authoritative size and history caps are in
[`src/api/request_limits.py`](src/api/request_limits.py).

Catch photo URLs require the catch owner's bearer token in the `Authorization`
header. `GET /photos/{name}` returns 401 without authentication and 404 when the
photo is missing or belongs to another user. Photo uploads exceeding the pixel
cap return 400 before resizing; the upload limits are defined in
[`src/services/photo_storage.py`](src/services/photo_storage.py).

These three routes share each account's daily budget: a chat or text trip submission costs
one unit, and a photo trip costs one plus `PHOTO_COST` per uploaded photo (defined in
[`src/api/request_limits.py`](src/api/request_limits.py)). Units are reserved atomically
after initial validation and before model work; later failures do not refund them.
Insufficient account budget returns 429. Budgets reset on the server's next calendar day.
The optional server-wide budget and its configuration are documented in
[`deploy/README.md`](deploy/README.md). Both API and terminal chat stop repeated tool
lookups at `MAX_AGENT_ITERATIONS` in [`src/agent/chat.py`](src/agent/chat.py), asking you
to narrow the question or ask again if the cap is reached.

A public deployment is prepared but not live until the steps are run: the static app (`app/`) on Vercel and the API on Fly.io with the database on a volume. Anyone with the link gets a read-only demo with no sign-in (tier 1 spots in a capped map area, a saved example in place of the live coach, nothing saved); everything else needs a token or invite code. Set `FISHBOT_PUBLIC_DEMO=0` to turn the demo off. `FISHBOT_CORS_ORIGINS` limits which sites a browser lets call the API. The setup, what to seed versus re-ingest, and the login and secret steps are in [`deploy/README.md`](deploy/README.md).

Use **Feedback** in the app's shared header on any screen to send a short message
and an optional request ID. Sign in first if you are browsing the demo. The form
records the screen you opened it from, without the URL's query or token.
`POST /feedback` requires a bearer token and accepts `text`, `page`, and optional
`request_id`; validation constraints live in
[`FeedbackRequest`](src/models/feedback.py). It returns HTTP 201 with the saved
`id`. The operator can read submissions in `GET /admin/dashboard`'s
`unread_feedback` list using `X-Api-Key`: each entry includes the tester's username,
page, message, optional request ID and creation time, newest first. Reading the
dashboard does not mark feedback as read.

The weekly data refresh is `make weekly-ingest`. It reads the list of areas (label, lat, lng, radius and which sources to run) from each jurisdiction's `plugin.py` under `src/ingest/jurisdictions/<code>/` and runs each one through the ingest services in the CLI process, one after another, then prints what each dataset stored and what failed. Edit that jurisdiction's `cron_areas` to add or drop an area. To run one source for one area, use `uv run python -m src.cli.main ingest-source CA-BC hydro_network --area "Fraser River Lower Mainland"` (use `global` or a source with a runner in that jurisdiction’s plugin). Use `--lat` and `--lng` instead of `--area` for an ad-hoc location; `--radius` overrides the selected source’s radius in kilometres. Region-wide sources need no area. To use a custom schedule, pass `weekly-ingest --areas path/to/areas.json`; the JSON has an `areas` list of [`IngestArea`](src/models/ingest_area.py) records, with source names from the plugins or `global`. To preview without fetching anything:

```bash
uv run python -m src.cli.main weekly-ingest --dry-run
```

To run it every week, add a line to your crontab (`crontab -e`), adjusting the path:

```
0 2 * * 0  cd /path/to/fishbot && PATH=$HOME/.local/bin:$PATH make weekly-ingest >> data/weekly_ingest.log 2>&1
```

The command exits non-zero when any dataset failed, so the log shows the run that needs attention.

Ingest diagnostics persist in SQLite's `ingest_runs` ledger for source invocations
wrapped by the CLI and area runners. Each row records the source, jurisdiction
and area when available, start and finish times, fetched/stored/skipped counts,
empty-response count and share, status, and error. Counts use each adapter's unit
of work (for example, pages, stations, or resources), so fetched is not a row total.
An empty-majority warning uses the thresholds defined in
[`src/services/ingest_runs.py`](src/services/ingest_runs.py). Recorded errors mark
the run failed even when an adapter continues with partial results; these caught
errors do not necessarily make the CLI exit non-zero. Ledger write failures are
logged while ingestion continues: a failed start can leave no row, and a failed
finalization can leave a row `running`. Interrupted runs can also remain `running`
if finalization never executes.

Inspect `GET /admin/dashboard` with the `X-Api-Key` header: `ingest_status.runs`
contains the latest 100 ledger rows, newest first, alongside the existing
observation coverage counts. Use this history to distinguish an empty response
from a recorded failure across refreshes.

## Project scope

Open **Data sources** in the app footer or the map attribution control for source-specific licences, terms and links, including planned registry sources marked as not serving data. The list comes from `GET /attributions`; per-source metadata is maintained in the [jurisdiction plugins](src/ingest/jurisdictions/), with global credits in [the attributions service](src/services/attributions.py).

No scraping of Instagram, Facebook, TikTok, FishBrain, FishAngler or similar platforms — this is enforced in code, not just documented. Synthesising public information is fine; reconstructing deliberately hidden locations is not. Spot discovery output stays personal — there are no export features that would broadcast location lists.

## License

MIT

---

Personal project. Plans to expand for public use once the data layer is solid. Not currently accepting contributions.
