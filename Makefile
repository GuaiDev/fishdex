.PHONY: run serve app test lint format ingest weekly-ingest ingest-hydat ingest-trca harvest-ca recent build-features train-sdm compute-access compute-untapped build-stretches build-anchors build-spots export-map

run:
	uv run python -m src.cli.main run

# API on this machine, against the local database (data/fishing.db).
# Bound to localhost only; pass SERVE_HOST=0.0.0.0 to reach it from a phone on the
# same network.
SERVE_HOST ?= 127.0.0.1
SERVE_PORT ?= 8000
serve:
	uv run python -m src.cli.main serve --host $(SERVE_HOST) --port $(SERVE_PORT)

# The web app (app/): plain files, no build. Needs the API running (make serve) and a token
# (uv run python -m src.cli.main token). Opens at http://localhost:8765/app/
APP_PORT ?= 8765
app:
	python3 app/serve.py $(APP_PORT)

test:
	uv run pytest tests/

lint:
	uv run ruff check src/ tests/

format:
	uv run ruff format src/ tests/

ingest:
	uv run python -m src.cli.main ingest

# Every area the jurisdiction plugins schedule (src/ingest/jurisdictions/*/plugin.py), run in sequence against the local
# database. Replaces the old weekly GitHub Action. Preview without fetching:
#   uv run python -m src.cli.main weekly-ingest --dry-run
# Schedule it weekly with cron (Sundays 2am local time; cron's PATH is short,
# so add uv's directory if `which uv` is not /usr/bin or /bin):
#   0 2 * * 0  cd /path/to/fishbot && PATH=$HOME/.local/bin:$PATH make weekly-ingest >> data/weekly_ingest.log 2>&1
weekly-ingest:
	uv run python -m src.cli.main weekly-ingest

ingest-hydat:
	uv run python -m src.cli.main ingest-hydat

# Conservation Authority fish community surveys — abundance and real absences.
ingest-trca:
	uv run python -m src.cli.main ingest-trca

# Discovery only, writes no records. Plain HTTP and no model calls, so this is
# free to run on a schedule; the report names any authority that publishes fish
# data without an adapter yet. Safe for cron:
#   0 4 * * 1  cd /path/to/fishbot && make harvest-ca
harvest-ca:
	uv run python -m src.cli.main harvest-ca

recent:
	uv run python -m src.cli.main recent

build-features:
	uv run python -m src.cli.main build-features

train-sdm:
	uv run python -m src.cli.main train-sdm

compute-access:
	uv run python -m src.cli.main compute-access

compute-untapped:
	uv run python -m src.cli.main compute-untapped

# Explore map, Level 1: named fishing stretches from data/curation/. Fetches the
# OHN network for the curation file's build area (cached 30 days), so the first
# run needs the network; later runs are offline until the cache expires.
# Level 2 anchors (confluences, dams, lake mouths, access points) and spots are
# rebuilt by build-stretches, because rebuilding stretches clears them.
# build-anchors refreshes anchors and then spots, e.g. after OpenStreetMap data.
# These long map builds are capped when systemd-run is available. Override the
# default limit with BUILD_MEM_MAX, e.g. `make build-stretches BUILD_MEM_MAX=6G`.
BUILD_MEM_MAX ?= 4G

define with_build_memory_cap
if command -v systemd-run >/dev/null 2>&1; then \
	systemd-run --user --scope -p MemoryMax=$(BUILD_MEM_MAX) -p MemorySwapMax=0 -- $(1); \
else \
	$(1); \
fi
endef
comma := ,

build-stretches:
	$(call with_build_memory_cap,uv run python -m src.cli.main build-stretches)

build-anchors:
	$(call with_build_memory_cap,uv run python -c "from pathlib import Path; from src.cli.main import get_db$(comma) _print_anchor_report; from src.services.stretch_anchors import build_anchors; _print_anchor_report(build_anchors(get_db()$(comma) Path('data/curation/stretches_ca_on.toml')))")
	$(call with_build_memory_cap,uv run python -m src.cli.main build-spots)

# Spots are derived from the stored anchors; build-anchors runs them in a separate process.
build-spots:
	$(call with_build_memory_cap,uv run python -m src.cli.main build-spots)

export-map:
	uv run python -m src.cli.export_map
	@echo "Open data/processed/map_index.html in your browser."
