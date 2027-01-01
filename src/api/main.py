"""FishDex FastAPI server.

Exposes the chat agent over HTTP for mobile and web clients.
Start with: uv run fishbot serve
"""

import hashlib
import json
import logging
import math
import os
import secrets
import sys
import time
import uuid
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

from rich.logging import RichHandler

# Configure stdout logging before any other module runs.
# basicConfig is a no-op if handlers are already attached (e.g. a parent process
# configured logging); the explicit setLevel always runs and prevents the root
# logger's default WARNING level from silently dropping INFO messages in
# background tasks.
logging.basicConfig(
    stream=sys.stdout,
    level=logging.DEBUG,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logging.getLogger().setLevel(logging.INFO)


class _JsonFormatter(logging.Formatter):
    """Emit one JSON object per log record for hosted log ingestion."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(getattr(record, "fields", {}))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"), default=str)


for _handler in logging.getLogger().handlers[:]:
    if isinstance(_handler, RichHandler):
        logging.getLogger().removeHandler(_handler)
        _handler.close()
        _handler = logging.StreamHandler(sys.stdout)
        logging.getLogger().addHandler(_handler)
    # Keep test and host-provided capture handlers' formatters intact. They
    # may inspect LogRecord.message, which Formatter.format() populates.
    if isinstance(_handler, logging.StreamHandler) and _handler.stream is sys.stdout:
        _handler.setFormatter(_JsonFormatter())

# These sit below basicConfig on purpose — see the comment above. Importing
# FastAPI first lets it attach handlers to the root logger, after which
# basicConfig becomes a no-op and background-task INFO messages vanish.
# Same reason the PHOTOS_DIR import further down already carries one.
from fastapi import (  # noqa: E402
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from src.api.rate_limit import SlidingWindowLimiter  # noqa: E402
from src.api.request_limits import (  # noqa: E402
    MAX_CATCHES_JSON_CHARS,
    MAX_LOG_TEXT_CHARS,
    MAX_MESSAGE_CHARS,
    MAX_PHOTOS,
    PHOTO_COST,
    BodySizeLimitMiddleware,
    require_text,
    sanitize_history,
)
from src.models.feedback import FeedbackRequest  # noqa: E402
from src.models.pin import (  # noqa: E402
    PinCreate,
    PinLinkCreate,
    PinMerge,
    PinUpdate,
    RecalledVisitCreate,
    SessionUpdate,
    TodaySort,
    TripPinRating,
)
from src.models.user_context import UserContext  # noqa: E402
from src.models.weed_report import WeedReportCreate, WeedReportUpdate  # noqa: E402
from src.settings import default_jurisdiction, default_region, demo_center  # noqa: E402
from src.storage.profile import get_user_home  # noqa: E402


def verify_api_key(x_api_key: str = Header(None)) -> None:
    """Verify admin API key for protected endpoints.

    Fails closed: if FISHBOT_API_KEY is unset or empty the endpoint refuses with
    503 (server not configured) rather than letting everyone in. A wrong or
    missing X-Api-Key header is 401.
    """
    expected = os.environ.get("FISHBOT_API_KEY")
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="FISHBOT_API_KEY is not set on the server; admin endpoints are disabled.",
        )
    if not x_api_key or not secrets.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid API key")


def get_current_user(authorization: str = Header(None), request: Request = None) -> dict:
    """Extract and validate user from Authorization: Bearer <token> header."""
    from src.auth.auth import get_user_from_token
    from src.storage.database import get_db

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")
    token = authorization.replace("Bearer ", "").strip()
    db = get_db()
    user = get_user_from_token(db, token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if request is not None:
        request.state.user_id = user.get("id")
    return user


def public_demo_enabled() -> bool:
    """The read-only demo is on unless FISHBOT_PUBLIC_DEMO is set to 0/false/off/no."""
    return os.environ.get("FISHBOT_PUBLIC_DEMO", "1").strip().lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def get_user_or_demo(authorization: str = Header(None), request: Request = None) -> dict:
    """Read-only routes the public demo shows: a real user if a token is sent, else the demo.

    A request with no Authorization header is the demo caller: `id` is None, so every
    per-user lookup (weed reports, "new to you") sees nobody and returns nothing personal.
    A token that is sent must still be valid; a stale one is a 401, not a silent demo,
    so the app can ask the person to sign in again. Never use this on a route that
    writes, calls the model, or is not meant for the public.
    """
    if authorization:
        return get_current_user(authorization, request)
    if not public_demo_enabled():
        raise HTTPException(status_code=401, detail="Not authenticated")
    if request is not None:
        request.state.user_id = None
    return {"id": None, "username": "demo", "display_name": "Demo", "role": "demo", "demo": True}


def get_current_user_or_apikey(
    authorization: str = Header(None),
    x_api_key: str = Header(None),
    request: Request = None,
) -> dict:
    """Accept either Bearer token (users) or X-Api-Key (admin fallback)."""
    from src.auth.auth import get_user_from_token
    from src.storage.database import get_db

    if authorization and authorization.startswith("Bearer "):
        token = authorization.replace("Bearer ", "").strip()
        db = get_db()
        user = get_user_from_token(db, token)
        if user:
            if request is not None:
                request.state.user_id = user.get("id")
            return user
    expected = os.environ.get("FISHBOT_API_KEY")
    if expected and x_api_key and secrets.compare_digest(x_api_key.encode(), expected.encode()):
        user = {"id": 1, "username": "jason", "role": "admin", "daily_message_limit": 9999}
        if request is not None:
            request.state.user_id = user["id"]
        return user
    raise HTTPException(status_code=401, detail="Not authenticated")


def get_user_context(user: dict = Depends(get_current_user)) -> UserContext:
    """The signed-in caller, built once per request (FastAPI caches the dependency)."""
    return UserContext.from_row(user)


def get_demo_context(user: dict = Depends(get_user_or_demo)) -> UserContext:
    """A signed-in caller, or the signed-out demo (`user_id` None, `is_demo` True)."""
    return UserContext.from_row(user)


def get_apikey_context(user: dict = Depends(get_current_user_or_apikey)) -> UserContext:
    """A bearer-token caller, or the operator's API key (the admin user)."""
    return UserContext.from_row(user)


_log = logging.getLogger(__name__)


def _internal_error(request: Request, exc: Exception) -> HTTPException:
    """A generic 500 for the client; the real exception goes to the log, keyed by request id.

    str(exc) can carry file paths, SQL and library internals, none of which belong in a
    response body. The id in the body matches the X-Request-ID header and the log line.
    """
    request_id = getattr(request.state, "request_id", "unknown")
    _log.error(
        "unhandled_exception request_id=%s route=%s",
        request_id,
        request.url.path,
        exc_info=exc,
    )
    return HTTPException(
        status_code=500,
        detail=f"Internal server error. Quote request id {request_id} if you report this.",
    )


@asynccontextmanager
async def lifespan(app):
    # Re-assert INFO level after uvicorn's own logging.config.dictConfig() runs.
    # Without this, uvicorn leaves the root logger at WARNING and silently drops
    # every INFO message emitted by background ingest tasks.
    logging.getLogger().setLevel(logging.INFO)

    from src.storage.database import get_db, migrate

    # The one place the API changes the schema. Requests only open the database.
    db = get_db()
    applied = migrate(db)
    if applied:
        _log.info("[startup] applied %d migration(s): %s", len(applied), applied[-1].name)

    count = db.execute("SELECT COUNT(*) FROM map_segments").fetchone()[0]
    if count == 0:
        try:
            import json

            map_file = "data/processed/map_data.json"
            if os.path.exists(map_file):
                print("[startup] Importing map segments...")
                with open(map_file) as f:
                    data = json.load(f)
                rows = []
                for feat in data["features"]:
                    coords = feat["geometry"]["coordinates"]
                    p = feat["properties"]
                    rows.append(
                        {
                            "ogf_id": p["ogf_id"],
                            "lat": coords[1],
                            "lng": coords[0],
                            "score_balanced": p.get("untapped_score_balanced"),
                            "score_easy": p.get("untapped_score_easy"),
                            "score_adventure": p.get("untapped_score_adventure"),
                            "habitat_score": p.get("habitat_score"),
                            "access_score": p.get("access_score"),
                            "stream_order": p.get("stream_order"),
                            "watercourse_name": p.get("watercourse_name"),
                            "nearest_named_stream": p.get("nearest_named_stream"),
                            "is_confluence": 1 if p.get("is_confluence_segment") else 0,
                            "connected_to_waterbody": 1 if p.get("connected_to_waterbody") else 0,
                            "observation_pressure": p.get("observation_pressure"),
                            "google_maps_url": p.get("google_maps_url"),
                            "swoop_url": p.get("swoop_url"),
                        }
                    )
                    if len(rows) >= 1000:
                        db["map_segments"].insert_all(rows, ignore=True)
                        db.conn.commit()
                        rows = []
                if rows:
                    db["map_segments"].insert_all(rows, ignore=True)
                    db.conn.commit()
                final = db.execute("SELECT COUNT(*) FROM map_segments").fetchone()[0]
                print(f"[startup] Imported {final:,} map segments.")
        except Exception as e:
            print(f"[startup] Map segment import failed: {e}")

    yield


# The interactive docs and the schema list every route and parameter, so they stay off unless
# FISHBOT_ENABLE_DOCS=1 (local development).
_docs_enabled = os.environ.get("FISHBOT_ENABLE_DOCS", "").strip() == "1"

app = FastAPI(
    title="FishBot API",
    description="Personal fishing intelligence platform",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


@app.middleware("http")
async def request_observability(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", "").strip()
    if (
        not request_id
        or len(request_id) > 128
        or any(ord(char) < 33 or ord(char) > 126 for char in request_id)
    ):
        request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000
        route = request.scope.get("route")
        route_name = getattr(route, "path", request.url.path)
        user_id = getattr(request.state, "user_id", None)
        user_hash = (
            hashlib.sha256(str(user_id).encode()).hexdigest()[:16] if user_id is not None else None
        )
        _log.info(
            "http_request",
            extra={
                "fields": {
                    "request_id": request_id,
                    "route": route_name,
                    "status": status_code,
                    "latency_ms": round(elapsed_ms, 2),
                    "user_hash": user_hash,
                }
            },
        )


# CORS: FISHBOT_CORS_ORIGINS is a comma-separated list of origins allowed to call the API from
# a browser (the hosted app's address); "*" opts in to any origin. Unset allows only loopback
# origins (localhost, 127.0.0.1, [::1] on any port), which is what `make app` needs. Auth is a
# Bearer header, never a cookie, so credentials stay off.
_LOOPBACK_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_cors_raw = os.environ.get("FISHBOT_CORS_ORIGINS", "").strip()
_cors_origins = [o.strip().rstrip("/") for o in _cors_raw.split(",") if o.strip()]

# `serve` and the Dockerfile record their bind address here (uvicorn run by hand leaves it unset).
_bind_host = os.environ.get("FISHBOT_BIND_HOST", "").strip()
if _bind_host and _bind_host not in _LOOPBACK_HOSTS and not _cors_origins:
    _log.warning(
        "API is bound to %s but FISHBOT_CORS_ORIGINS is unset, so browsers may only call it "
        "from loopback origins. Set FISHBOT_CORS_ORIGINS to the app's address.",
        _bind_host,
    )

# Added before CORS so CORS wraps it and a 413 still reaches the browser readable.
app.add_middleware(BodySizeLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=None if _cors_origins else _LOOPBACK_ORIGIN_REGEX,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static files (mobile log page)
_static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(_static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=_static_dir), name="static")


@app.get("/privacy", include_in_schema=False)
def get_privacy():
    """Public privacy note, available before signing in."""
    return FileResponse(Path(_static_dir) / "privacy.html", media_type="text/html")


@app.get("/photos/{name}")
def get_photo(name: str, user: UserContext = Depends(get_user_context)):
    """Serve a catch photo only to the catch's owner."""
    from src.services.photo_storage import PHOTOS_DIR
    from src.storage.database import get_db
    from src.storage.photo_import import import_photo_paths

    root = PHOTOS_DIR.resolve()
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        raise HTTPException(status_code=404, detail="Photo not found")

    db = get_db()
    try:
        # JSON trip logs can carry a client-supplied URL. Only an uploaded
        # photo also has the server-written disk path; a copied URL grants nothing.
        owned = any(
            Path(row["photo_path"]).resolve() == path
            for row in db.query(
                "SELECT photo_path FROM catches "
                "WHERE user_id = ? AND photo_url = ? AND photo_path IS NOT NULL",
                [user.user_id, f"/photos/{name}"],
            )
        ) or any(
            Path(p).resolve() == path
            for p in import_photo_paths(db, user.user_id, f"/photos/{name}")
        )
    finally:
        db.conn.close()
    if not owned:
        raise HTTPException(status_code=404, detail="Photo not found")
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})


def _hour_to_time_of_day(hour: int) -> str:
    if hour < 6:
        return "night"
    if hour < 9:
        return "dawn"
    if hour < 12:
        return "morning"
    if hour < 14:
        return "midday"
    if hour < 17:
        return "afternoon"
    if hour < 20:
        return "evening"
    return "night"


# --- Request / Response models ---


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str
    conversation_history: list[ChatMessage] | None = []


class ChatResponse(BaseModel):
    reply: str
    conversation_history: list[ChatMessage]
    tool_calls_made: list[str] | None = []


# --- Endpoints ---


@lru_cache(maxsize=1)
def _map_artifact_info() -> tuple[str | None, int | None]:
    """Return the baked map artifact digest and its declared segment count."""
    map_file = Path("data/processed/map_data.json")
    try:
        content = map_file.read_bytes()
        metadata = json.loads(content).get("metadata", {})
        return hashlib.sha256(content).hexdigest(), int(metadata["segment_count"])
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


@app.get("/health/live")
def health_live():
    """Process liveness; deliberately independent of database and map availability."""
    return {"status": "ok"}


@app.get("/health/ready")
def health_ready():
    """Check schema and map artifact row counts, not loaded content identity.

    Same-count artifact content changes are not detected; use the reseed procedure.
    """
    from src.storage.database import MIGRATIONS, get_db

    checks: dict[str, bool] = {}
    details: dict[str, object] = {}
    try:
        db = get_db()
        db.execute("SELECT 1").fetchone()
        checks["db_opens"] = True
        tables = set(db.table_names())
        schema_version = None
        if "schema_migrations" in tables:
            row = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
            schema_version = row[0]
        details["schema_version"] = schema_version
        details["schema_version_expected"] = len(MIGRATIONS)
        checks["schema_version"] = schema_version == len(MIGRATIONS)

        map_digest, segment_floor = _map_artifact_info()
        details["map_artifact_digest"] = map_digest
        details["row_floors"] = {"map_segments": segment_floor}
        if "map_segments" in tables:
            map_rows = db.execute("SELECT COUNT(*) FROM map_segments").fetchone()[0]
        else:
            map_rows = 0
        details["map_rows"] = {"map_segments": map_rows}
        checks["map_artifact_consistent"] = (
            map_digest is not None and map_rows > 0 and map_rows == segment_floor
        )
        checks["map_row_floors"] = segment_floor is not None and map_rows >= segment_floor

        # Beta serves the deploy's jurisdiction. Species ranges record membership
        # as a JSON list; the other three datasets carry a single jurisdiction per row.
        jurisdiction = default_jurisdiction()
        details["served_jurisdiction"] = jurisdiction
        for table in ("spots", "water_bodies", "species_ranges", "stream_segments"):
            count = 0
            if table in tables:
                predicate = (
                    "EXISTS (SELECT 1 FROM json_each(jurisdictions_present) WHERE value = ?)"
                    if table == "species_ranges"
                    else "jurisdiction = ?"
                )
                count = db.execute(
                    f'SELECT COUNT(*) FROM "{table}" WHERE {predicate}', [jurisdiction]
                ).fetchone()[0]
            details["row_floors"][table] = 1
            details["map_rows"][table] = count
            checks[f"{table}_row_floor"] = count >= 1
    except Exception:
        checks.setdefault("db_opens", False)
        checks["schema_version"] = False
        checks["map_artifact_consistent"] = False
        checks["map_row_floors"] = False
    finally:
        if "db" in locals():
            db.conn.close()

    ready = all(checks.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"status": "ready" if ready else "not_ready", "checks": checks, **details},
    )


@app.get("/health")
def health():
    return {"status": "ok", "service": "fishbot"}


def _onboarding_questions():
    """The question set to serve, or a 503: with no readable question set, nobody signs up
    (no account without the questionnaire, so the safe failure is no account at all)."""
    from src.services.questionnaire import load_question_set

    try:
        return load_question_set()
    except Exception:
        _log.exception("the onboarding question set could not be loaded")
        raise HTTPException(
            status_code=503,
            detail="Sign-up is not open yet: the onboarding questions are not ready.",
        )


@app.get("/onboarding/questions")
def onboarding_questions():
    """The questions every new account answers before it exists. Public: it is read
    before sign-up. All of them are required; there is no skipping, and every one has a
    "not sure" answer so an honest "I don't know" never blocks an account."""
    qs = _onboarding_questions()
    return {"version": qs.version, "questions": [q.model_dump() for q in qs.questions]}


# Place search for the starting-area question. It is read before an account exists, so it
# is public, and limited by who asks (their address) and by one shared allowance for the
# lookups that actually reach the upstream service (cached answers are free).
_place_search_per_client = SlidingWindowLimiter(limit=20, window_s=300)
_place_search_upstream = SlidingWindowLimiter(limit=30, window_s=60)


def _client_key(request: Request) -> str:
    """Who is asking: the address Fly's edge saw (it sets the header, a client cannot), else
    the connection's own. Only the shared upstream allowance is relied on if that is spoofed."""
    return request.headers.get("fly-client-ip") or (request.client.host if request.client else "")


@app.get("/places/search")
def search_places(request: Request, q: str = ""):
    """Search for a place by name, for the starting-area question. Public and rate-limited.

    `q` is a town, lake, river or park (3 to 100 characters). Returns
    `{"query", "results": [{"name", "label", "lat", "lng", "kind"}], "attribution"}`; the
    `label` carries the region as the source names it, so two towns of one name can be told
    apart. An empty `results` is a real answer (no such place). 400 for text that cannot be
    searched, 429 with Retry-After when asking too often, 503 when the lookup service is
    not reachable (the person can still tap the map or answer Not sure).
    """
    from src.services import place_search

    try:
        query = place_search.clean_query(q)
    except place_search.BadQuery as e:
        raise HTTPException(status_code=400, detail=str(e))
    ok, retry = _place_search_per_client.allow(_client_key(request))
    if not ok:
        raise HTTPException(
            status_code=429,
            detail="Too many searches. Wait a moment, or tap the map instead.",
            headers={"Retry-After": str(retry)},
        )
    hits = place_search.cached(query)
    if hits is None:
        ok, retry = _place_search_upstream.allow()
        if not ok:
            raise HTTPException(
                status_code=429,
                detail="Place search is busy. Try again in a moment, or tap the map instead.",
                headers={"Retry-After": str(retry)},
            )
        try:
            hits = place_search.lookup(query)
        except place_search.PlaceSearchUnavailable:
            _log.warning("place search upstream unavailable", exc_info=True)
            raise HTTPException(
                status_code=503,
                detail="Place search is not available right now. Tap the map or choose Not sure.",
            )
    return JSONResponse(
        {
            "query": query,
            "results": [h.model_dump() for h in hits],
            "attribution": "Place search © OpenStreetMap contributors",
        },
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.post("/auth/signup")
def signup(body: dict):
    """
    Redeem an invite code and create an account, with an answer to every onboarding question.
    Body: {"code": "A3KX9P2Q", "username": "jake", "display_name": "Jake",
           "answers": {<question id>: <answer>, ...},
           "presented_order": {<pair id>: ["a", "b"] | ["b", "a"], ...}}  (optional: the
           left-to-right order each this-or-that pair was shown in, kept with its answer)
           (questions: GET /onboarding/questions)
    Returns: {"token": "...", "user_id": N, "username": "..."}
    Missing, unknown or invalid answers are a 422 naming each question; no account is made.
    """
    from src.auth.auth import redeem_invite_code
    from src.storage.database import get_db

    code = body.get("code", "").strip()
    username = body.get("username", "").strip()
    display_name = body.get("display_name", "").strip()

    if not code or not username:
        raise HTTPException(status_code=400, detail="code and username are required")
    if len(username) < 2 or len(username) > 20:
        raise HTTPException(status_code=400, detail="Username must be 2-20 characters")
    if not username.isalnum():
        raise HTTPException(status_code=400, detail="Username must be letters and numbers only")

    questions = _onboarding_questions()
    db = get_db()
    result = redeem_invite_code(
        db,
        code,
        username,
        display_name,
        questions=questions,
        answers=body.get("answers"),
        presented_order=body.get("presented_order"),
    )
    if not result["success"]:
        if "problems" in result:
            raise HTTPException(
                status_code=422,
                detail={"message": result["error"], "problems": result["problems"]},
            )
        raise HTTPException(status_code=400, detail=result["error"])

    return {
        "token": result["token"],
        "user_id": result["user_id"],
        "username": username,
        "display_name": display_name or username,
    }


@app.post("/auth/logout")
def logout(authorization: str = Header(None)):
    """Revoke the bearer token on this request; it answers 401 from now on."""
    from src.auth.auth import get_user_from_token, revoke_token
    from src.storage.database import get_db

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")
    token = authorization.replace("Bearer ", "").strip()
    db = get_db()
    if not get_user_from_token(db, token):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    revoke_token(db, token)
    return {"ok": True}


@app.get("/auth/me")
def me(user: UserContext = Depends(get_user_context)):
    """Return current user info."""
    from src.auth.auth import check_rate_limit
    from src.storage.database import get_db

    db = get_db()
    usage = check_rate_limit(db, user.user_id, user.daily_message_limit)
    return {
        "user_id": user.user_id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "usage_today": usage["used"],
        "daily_limit": usage["limit"],
    }


def _reserve_model_spend(user: UserContext, cost: int = 1) -> None:
    """Spend `cost` units of today's model budget, or raise 429 (own limit) / 503 (server's).

    Call this after cheap validation (so a malformed request is free) and before any
    model call. The units are not refunded when the request later fails.
    """
    from src.auth.auth import reserve_usage
    from src.storage.database import get_db

    limit = user.daily_message_limit
    result = reserve_usage(get_db(), user.user_id, limit, cost)
    if result["allowed"]:
        return
    if result["reason"] == "global":
        raise HTTPException(
            status_code=503,
            detail="FishBot has used its model budget for today. Try again tomorrow.",
        )
    raise HTTPException(
        status_code=429,
        detail=f"Daily message limit reached ({limit} messages/day). Try again tomorrow.",
    )


@app.post("/chat")
def chat(request: Request, body: dict, user: UserContext = Depends(get_user_context)):
    """Send a message to FishDex; see README.md for the request and limit contract."""
    from src.agent.chat import run_chat_api
    from src.services.coverage.notice import coach_notice
    from src.storage.database import get_db

    message = require_text(body.get("message"), "message", MAX_MESSAGE_CHARS)
    messages = sanitize_history(body.get("conversation_history"))
    messages.append({"role": "user", "content": message})
    session_id = body.get("session_id")

    _reserve_model_spend(user)
    try:
        result = run_chat_api(
            messages,
            session_id=session_id,
            user_id=user.user_id,
            request_id=getattr(request.state, "request_id", None),
        )
        notice = coach_notice(get_db(), message)
        if notice and result.get("reply"):
            result["reply"] = f"{notice}\n\n{result['reply']}"
            # Keep the history returned to clients consistent with the visible answer.
            if result.get("messages") and result["messages"][-1].get("role") == "assistant":
                result["messages"][-1]["content"] = result["reply"]
        return result
    except Exception as e:
        raise _internal_error(request, e) from e


def _normalize_structured_catches(
    catches_json: str | None, extra_photos: list[dict | None] | None
) -> list[dict]:
    """Parse and sanitize the multi-catch UI's catches_json field into the
    shape trip_logger.log_session expects.

    Never raises — malformed/absent catches_json degrades to "no structured
    catches", which is exactly log_session's existing NL-only behavior, not
    a request failure. extra_photos[i] (already-saved {"path", "url"} dicts
    from /log-trip/photo's `photos[]` field) is attached to catches_json[i]
    by index position, per the multi-photo contract.

    source (optional — "fast_tally" | "detailed", anything else normalized
    to None) and caught_at (optional — the client's ISO tap timestamp) flow
    through to log_session for the fast-tally logging feature: source lets
    log_session tell an anonymous "+1 fish" tap apart from a detailed card
    left with no species, and caught_at preserves the tap's actual time
    since every catch in a session is inserted together at submit time.
    """
    if not catches_json:
        return []
    try:
        raw_list = json.loads(catches_json)
    except (json.JSONDecodeError, TypeError):
        _log.warning("catches_json was not valid JSON — ignoring it, falling back to text only")
        return []
    if not isinstance(raw_list, list):
        _log.warning("catches_json was not a JSON array — ignoring it, falling back to text only")
        return []

    from src.services.trip_logger import parse_size_to_cm

    normalized = []
    for i, entry in enumerate(raw_list):
        if not isinstance(entry, dict):
            continue
        species = entry.get("species")
        species = species.strip() if isinstance(species, str) and species.strip() else None
        # A missing or unusable count is stored as NULL, not guessed: "count
        # it as one fish" is a rule applied where fish are added up.
        try:
            count = int(entry["count"]) if entry.get("count") is not None else None
        except (TypeError, ValueError):
            count = None
        if count is not None and count < 1:
            count = None
        bait = entry.get("bait")
        bait = bait.strip() if isinstance(bait, str) and bait.strip() else None
        size_raw = entry.get("biggest_size_cm")
        if size_raw is None:
            size_raw = entry.get("biggest_size")
        biggest_size_cm = parse_size_to_cm(size_raw)

        source = entry.get("source")
        source = source if source in ("fast_tally", "detailed") else None

        caught_at = entry.get("caught_at")
        caught_at = caught_at.strip() if isinstance(caught_at, str) and caught_at.strip() else None

        photo = extra_photos[i] if extra_photos and i < len(extra_photos) else None
        normalized.append(
            {
                "species": species,
                "count": count,
                "biggest_size_cm": biggest_size_cm,
                "bait": bait,
                "photo_path": photo["path"] if photo else None,
                "photo_url": photo["url"] if photo else None,
                "source": source,
                "caught_at": caught_at,
            }
        )
    return normalized


def _trip_times(started_at: str | None, ended_at: str | None) -> tuple[str | None, str | None]:
    """Validate the "Start fishing" timer's two ends. 400 rather than guess."""
    from pydantic import ValidationError

    from src.models.pin import SessionUpdate

    if not started_at and not ended_at:
        return None, None
    try:
        times = SessionUpdate(started_at=started_at or None, ended_at=ended_at or None)
    except ValidationError as e:
        raise HTTPException(
            status_code=400,
            detail="started_at/ended_at must be ISO 8601 times with a timezone, "
            f"ending after they start: {e.errors()[0]['msg']}",
        ) from e
    return (
        times.started_at.isoformat() if times.started_at else None,
        times.ended_at.isoformat() if times.ended_at else None,
    )


def _check_catches_json(catches_json: object) -> None:
    if catches_json is not None and (
        not isinstance(catches_json, str) or len(catches_json) > MAX_CATCHES_JSON_CHARS
    ):
        raise HTTPException(
            status_code=400,
            detail="'catches_json' must be a string of at most "
            f"{MAX_CATCHES_JSON_CHARS:,} characters",
        )


def _trip_input(text: object, notes: object, catches_json: str | None) -> tuple[str, str]:
    if text is not None or catches_json is None:
        text = require_text(text, "text", MAX_LOG_TEXT_CHARS)
    else:
        try:
            entries = json.loads(catches_json)
        except (json.JSONDecodeError, TypeError) as exc:
            raise HTTPException(
                status_code=400, detail="'catches_json' must be a JSON array"
            ) from exc
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise HTTPException(
                status_code=400, detail="'catches_json' must be an array of objects"
            )
        text = ""
    notes = require_text(notes, "notes", MAX_LOG_TEXT_CHARS) if notes not in (None, "") else ""
    return text, notes


def _log_trip_core(
    text: str,
    user: UserContext,
    photo_lat: float | None = None,
    photo_lng: float | None = None,
    photo_taken_at: str | None = None,
    photo_url: str | None = None,
    photo_path: str | None = None,
    catches_json: str | None = None,
    extra_photos: list[dict | None] | None = None,
    started_at: str | None = None,
    ended_at: str | None = None,
    selected_lat: float | None = None,
    selected_lng: float | None = None,
    selected_name: str | None = None,
    notes: str = "",
) -> dict:
    """Shared implementation behind /log-trip and /log-trip/photo.

    Photo GPS overrides text-parsed location for the primary stop.
    photo_path (internal disk path, never returned to clients) flows through
    to the catches table for photo-serving bookkeeping; photo_url is the
    URL clients use to display the image (access requirements are in README.md).

    Without text, structured catches and notes are persisted directly.

    catches_json (optional) carries the multi-catch logging UI's structured
    per-catch count/size/bait/photo — see _normalize_structured_catches and
    trip_logger.log_session. Omitted/empty is a complete no-op: pure
    NL-parsed behavior, unchanged, so existing callers (CLI logging, any
    caller that only ever sent `text`) don't regress.
    """
    from src.services.trip_logger import log_session
    from src.services.trip_parser import parse_session_from_text
    from src.services.trip_reflection import reflect_on_session
    from src.storage.database import get_db

    text = text.strip()
    if not text and catches_json is None:
        raise HTTPException(status_code=400, detail="'text' or 'catches_json' is required")
    started_at, ended_at = _trip_times(started_at, ended_at)

    if selected_lat is not None or selected_lng is not None:
        if (
            not isinstance(selected_lat, (int, float))
            or not isinstance(selected_lng, (int, float))
            or not math.isfinite(selected_lat)
            or not math.isfinite(selected_lng)
            or not -90 <= selected_lat <= 90
            or not -180 <= selected_lng <= 180
        ):
            raise HTTPException(
                status_code=400, detail="Selected location requires valid coordinates"
            )

    db = get_db()
    structured_catches = _normalize_structured_catches(catches_json, extra_photos)
    if text:
        parsed = parse_session_from_text(text, db, user_id=user.user_id)
    else:
        from datetime import UTC, datetime

        parsed = {
            "date": datetime.now(UTC).date().isoformat(),
            "overall_notes": notes,
            "stops": [{"species_caught": [], "was_productive": bool(structured_catches)}],
        }

    if selected_lat is not None and selected_lng is not None:
        if not parsed.get("stops"):
            parsed["stops"] = [{"species_caught": [], "was_productive": bool(structured_catches)}]
        parsed["stops"][0].update(
            lat=selected_lat,
            lng=selected_lng,
            location_text=selected_name or "",
            location_name=selected_name,
            location_method="user_selected",
            location_confidence=1.0,
            ohn_segment_id=None,
        )

    # Inject photo metadata into the first stop
    if parsed.get("stops") and (photo_lat is not None or photo_taken_at or photo_url):
        first_stop = parsed["stops"][0]

        if photo_lat is not None and photo_lng is not None:
            first_stop["photo_lat"] = photo_lat
            first_stop["photo_lng"] = photo_lng
            if not first_stop.get("lat"):
                first_stop["lat"] = photo_lat
                first_stop["lng"] = photo_lng
                first_stop["location_method"] = "photo_exif"
                first_stop["location_confidence"] = 0.95

        if photo_taken_at:
            first_stop["photo_taken_at"] = photo_taken_at
            try:
                from datetime import datetime

                dt = datetime.fromisoformat(photo_taken_at.replace("Z", "+00:00"))
                first_stop["hour_of_day"] = dt.hour
                first_stop["time_of_day"] = _hour_to_time_of_day(dt.hour)
                if not parsed.get("date"):
                    parsed["date"] = dt.date().isoformat()
            except Exception:
                pass

        if photo_url:
            first_stop["photo_url"] = photo_url
        if photo_path:
            first_stop["photo_path"] = photo_path

    # fallback_* let log_session synthesize a stop itself when
    # parse_session_from_text found none at all (e.g. generic text with no
    # location/narrative content) — see log_session's docstring. This is the
    # same photo/GPS metadata as the "Inject photo metadata into the first
    # stop" block above; that block is a no-op when parsed has no stops yet,
    # which is exactly the case this covers.
    result = log_session(
        parsed,
        db,
        user_id=user.user_id,
        structured_catches=structured_catches,
        fallback_lat=photo_lat,
        fallback_lng=photo_lng,
        fallback_photo_taken_at=photo_taken_at,
        fallback_photo_url=photo_url,
        fallback_photo_path=photo_path,
        started_at=started_at,
        ended_at=ended_at,
        text_free=not text,
    )

    # "What this outing tells us". One model call charged to this request's own
    # reservation. It never raises: a failed one leaves the trip saved and
    # `reflection` null, with the failure logged at WARNING.
    reflection = reflect_on_session(db, result["session_id"], user_id=user.user_id)

    # Re-query session_conditions rather than passing log_session's internal
    # conditions_result straight through — that dict is shaped for enrichment
    # diagnostics (raw provider payloads, timeout/error markers), not a
    # client-facing contract. This mirrors the columns GET /sessions already
    # exposes, so the summary card and the sessions list agree on shape.
    conditions_row = next(
        iter(
            db.execute(
                "SELECT air_temp_c, pressure_hpa, anomaly_flag "
                "FROM session_conditions sc JOIN sessions s ON s.id = sc.session_id "
                "WHERE sc.session_id = ? AND s.user_id = ?",
                [result["session_id"], user.user_id],
            ).fetchall()
        ),
        None,
    )
    conditions = None
    if conditions_row:
        conditions = {
            "air_temp_c": conditions_row[0],
            "pressure_hpa": conditions_row[1],
            "anomaly_flag": conditions_row[2],
        }

    return {
        "status": "logged",
        "session_id": result["session_id"],
        "stops_logged": result["stops_logged"],
        "location_method": parsed["stops"][0].get("location_method")
        if parsed.get("stops")
        else None,
        "location_name": parsed["stops"][0].get("location_name") if parsed.get("stops") else None,
        "photo_url": photo_url,
        "conditions": conditions,
        # Every logged catch starts unconfirmed — species is a text-parser/
        # photo-vision suggestion, not committed fact. Client must show these
        # for the user to confirm/correct via POST /catches/{id}/confirm-species.
        "pending_catches": result.get("pending_catches", []),
        # Every catch inserted this call (confirmed or not) — the FishDex
        # end-of-session summary card's totals/biggest-catch/PB-flag read
        # from this, not just pending_catches (which excludes already-
        # confirmed rows like typed species or fast-tally taps).
        "catches": result.get("catches", []),
        # Per stop: the pin it was linked to without asking (undoable), the
        # pins to choose between when several are in range, or a prompt to
        # pin a spot fished before. None when linking failed.
        "pin_links": result.get("pin_links"),
        "started_at": started_at,
        "ended_at": ended_at,
        "reflection": reflection,
    }


@app.post("/log-trip")
def log_trip(request: Request, body: dict, user: UserContext = Depends(get_apikey_context)):
    """Log a structured trip or natural language, with optional photo metadata.

    Body: {
        "text": "natural language trip description" (optional with catches_json),
        "notes": "unparsed session notes" (optional),
        "photo_lat": float (optional, from EXIF),
        "photo_lng": float (optional, from EXIF),
        "photo_taken_at": "ISO timestamp" (optional, from EXIF),
        "photo_url": "string" (optional),
        "catches_json": "string" (optional — JSON array of structured
            {species, count, biggest_size_cm|biggest_size, bait} from the
            multi-catch logging UI; see _normalize_structured_catches),
        "started_at", "ended_at": ISO 8601 with timezone (optional — the
            "Start fishing" timer's two ends)
    }
    JSON-only — does not accept an actual photo file. Kept for backward
    compatibility with callers that only send EXIF-derived
    metadata. Use POST /log-trip/photo to upload the photo file itself.
    """
    _check_catches_json(body.get("catches_json"))
    text, notes = _trip_input(body.get("text"), body.get("notes"), body.get("catches_json"))
    started_at, ended_at = _trip_times(body.get("started_at"), body.get("ended_at"))
    _reserve_model_spend(user)
    try:
        return _log_trip_core(
            text=text,
            user=user,
            selected_lat=body.get("selected_lat"),
            selected_lng=body.get("selected_lng"),
            selected_name=body.get("selected_name"),
            notes=notes,
            photo_lat=body.get("photo_lat"),
            photo_lng=body.get("photo_lng"),
            photo_taken_at=body.get("photo_taken_at"),
            photo_url=body.get("photo_url"),
            catches_json=body.get("catches_json"),
            started_at=started_at,
            ended_at=ended_at,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise _internal_error(request, e) from e


@app.post("/log-trip/photo")
def log_trip_with_photo(
    request: Request,
    text: str | None = Form(None),
    notes: str | None = Form(None),
    photo: UploadFile = File(...),
    selected_lat: float | None = Form(None),
    selected_lng: float | None = Form(None),
    selected_name: str | None = Form(None),
    photo_lat: float | None = Form(None),
    photo_lng: float | None = Form(None),
    photo_taken_at: str | None = Form(None),
    catches_json: str | None = Form(None),
    photos: list[UploadFile] | None = File(default=None),
    started_at: str | None = Form(None),
    ended_at: str | None = Form(None),
    user: UserContext = Depends(get_apikey_context),
):
    """Log a fishing trip with an actual photo file (multipart/form-data).

    Form fields: text (optional with catches_json), notes (optional),
    photo (required file — the session/first-stop photo, unchanged),
    photo_lat/photo_lng/photo_taken_at (optional,
    client-extracted EXIF/device-location fallback), catches_json (optional,
    see /log-trip's docstring), photos[] (optional, additive — extra photo
    files, one per catches_json entry by index position; the multi-catch
    UI doesn't send these yet, only `photo`, but the backend now accepts
    them). Stores photos on the server and returns the primary one's authenticated
    URL.
    """
    from src.services.photo_storage import save_photo

    # Before any file is written, so a refused request leaves no orphan photo.
    _check_catches_json(catches_json)
    text, notes = _trip_input(text, notes, catches_json)
    started_at, ended_at = _trip_times(started_at, ended_at)
    if len(photos or []) + 1 > MAX_PHOTOS:
        raise HTTPException(
            status_code=400, detail=f"Too many photos (limit {MAX_PHOTOS} per trip)"
        )
    n_photos = 1 + sum(1 for f in photos or [] if f and getattr(f, "filename", ""))
    _reserve_model_spend(user, cost=1 + PHOTO_COST * n_photos)
    try:
        saved = save_photo(photo)

        extra_photos: list[dict | None] = []
        for f in photos or []:
            # An absent multipart slot can still arrive as a filename-less
            # UploadFile depending on client — treat that as "no photo for
            # this index" rather than persisting a blank image.
            if not f or not getattr(f, "filename", ""):
                extra_photos.append(None)
                continue
            extra_photos.append(save_photo(f))

        return _log_trip_core(
            text=text,
            user=user,
            selected_lat=selected_lat,
            selected_lng=selected_lng,
            selected_name=selected_name,
            notes=notes,
            photo_lat=photo_lat,
            photo_lng=photo_lng,
            photo_taken_at=photo_taken_at,
            photo_url=saved["url"],
            photo_path=saved["path"],
            catches_json=catches_json,
            extra_photos=extra_photos,
            started_at=started_at,
            ended_at=ended_at,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise _internal_error(request, e) from e


@app.get("/sessions")
def get_sessions(request: Request, user: UserContext = Depends(get_user_context)):
    """Return logged sessions for the current user."""
    from src.storage.catches import get_catches_for_sessions
    from src.storage.database import get_db
    from src.storage.pins import pins_for_sessions

    db = get_db()
    try:
        rows = list(
            db.execute(
                """
            SELECT
                s.id, s.date, s.date_approx, s.overall_notes,
                st.location_name, st.location_text,
                GROUP_CONCAT(DISTINCT je.value) as species_caught,
                sc.air_temp_c, sc.pressure_hpa, sc.anomaly_flag,
                s.rating, s.started_at, s.ended_at, sc.session_id, s.reflection
            FROM sessions s
            LEFT JOIN stops st ON st.session_id = s.id
            LEFT JOIN json_each(st.species_caught) je ON 1=1
            LEFT JOIN session_conditions sc ON sc.session_id = s.id
            WHERE s.user_id = ? AND s.origin IS NOT 'photo_import'
            GROUP BY s.id
            ORDER BY s.id DESC
            LIMIT 50
        """,
                [user.user_id],
            ).fetchall()
        )

        session_ids = [r[0] for r in rows]
        catches_by_session = get_catches_for_sessions(db, session_ids, user_id=user.user_id)
        pins_by_session = pins_for_sessions(db, user.user_id, session_ids)

        sessions = []
        for r in rows:
            catches = catches_by_session.get(r[0], [])
            sessions.append(
                {
                    "id": r[0],
                    "date": r[1] or r[2],
                    "notes": r[3],
                    "location": r[4] or r[5] or "Unknown location",
                    "species_caught": [s.strip() for s in (r[6] or "").split(",") if s.strip()],
                    "conditions": {
                        "air_temp_c": r[7],
                        "pressure_hpa": r[8],
                        "anomaly_flag": r[9],
                    }
                    if r[13] is not None
                    else None,
                    # NULL = not rated, never a low rating. Times are absent
                    # for trips logged before the timer was saved.
                    "rating": r[10],
                    "started_at": r[11],
                    "ended_at": r[12],
                    # "What this outing tells us"; null when none was written.
                    "reflection": r[14],
                    # The pins this trip's stops link to, with the trip's
                    # rating at each (per pin on a multi-pin trip).
                    "pins": pins_by_session.get(r[0], []),
                    # Catches predating this feature have no photo — photo_url is
                    # simply None, callers must handle the no-photo case.
                    "catches": [
                        {
                            "species": c["species"],
                            "count": c["count"],
                            "biggest_size": c["biggest_size"],
                            "biggest_size_cm": c["biggest_size_cm"],
                            "bait": c["bait"],
                            "photo_url": c["photo_url"],
                        }
                        for c in catches
                    ],
                }
            )
        return {"sessions": sessions}
    except Exception as e:
        raise _internal_error(request, e) from e


@app.get("/conditions")
def get_conditions(
    user: UserContext = Depends(get_user_context),
    lat: float | None = None,
    lng: float | None = None,
):
    """Live conditions for the Chat coach's "showing its work" evidence panel.

    Reads through the *same* weather functions the chat agent's own
    get_conditions / get_pressure_trend tools call (src.services.weather ->
    src.ingest.global.weather), so the panel shows literally the data the
    coach reasons from, never a parallel source that could drift.

    Location resolves via a fallback chain so the panel is never empty:
      1. explicit lat/lng (frontend passes these only when the browser
         already has a *granted* geolocation permission — never prompts),
      2. the user's most recent trip that has real coordinates,
      3. the user's own home, then the deploy's default region, for brand-new users.
    The response labels which of these it used, and the real place name, so
    the UI can be honest about whose conditions it's showing.
    """
    import importlib

    # "global" is a Python keyword, so this subpackage can't be imported with a
    # normal `from src.ingest.global import weather` — same reason the weather
    # service itself reaches it via importlib. Reuse that exact module so this
    # endpoint reads through the identical code path the coach's tools use.
    _weather = importlib.import_module("src.ingest.global.weather")
    from src.services.weather_notes import note_for_user
    from src.storage.database import get_db

    if lat is not None and lng is not None:
        loc = {"lat": lat, "lng": lng, "name": "your current location", "source": "gps"}
    else:
        db = get_db()
        row = db.execute(
            """
            SELECT st.lat, st.lng, st.location_name, st.location_text
            FROM sessions s
            LEFT JOIN stops st ON st.session_id = s.id
            WHERE s.user_id = ? AND st.lat IS NOT NULL AND st.lng IS NOT NULL
            ORDER BY s.id DESC
            LIMIT 1
            """,
            [user.user_id],
        ).fetchone()
        if row and row[0] is not None:
            loc = {
                "lat": row[0],
                "lng": row[1],
                "name": row[2] or row[3] or "your last trip",
                "source": "last_trip",
            }
        else:
            stored = get_user_home(db, user.user_id)
            if stored is not None and stored[0] is not None:
                home = stored[0]
                loc = {
                    "lat": home.lat,
                    "lng": home.lng,
                    "name": home.name or "your home",
                    "source": "home",
                }
            else:
                loc = {**default_region(), "source": "regional_default"}

    try:
        conditions = _weather.get_current_conditions(loc["lat"], loc["lng"])
        trend = _weather.compute_pressure_trend(loc["lat"], loc["lng"])
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Conditions unavailable: {e}")

    # Literacy-gated, and a panel refresh is not proof it was read, so showing
    # it here records no exposure; the client reports a sighting via
    # POST /profile/concept-events using `pressure_note_term_id`.
    note = note_for_user(get_db(), user.user_id, trend.trend)

    return {
        "location": {
            "name": loc["name"],
            "lat": loc["lat"],
            "lng": loc["lng"],
            "source": loc["source"],
        },
        "time": conditions.time.isoformat(),
        "temperature_c": conditions.temperature_c,
        "humidity_pct": conditions.humidity_pct,
        "wind_speed_kmh": conditions.wind_speed_kmh,
        "cloud_cover_pct": conditions.cloud_cover_pct,
        "weather_code": conditions.weather_code,
        "pressure_hpa": conditions.pressure_hpa,
        "pressure_trend": trend.trend,
        "pressure_delta_24h_hpa": trend.delta_24h_hpa,
        "pressure_note": note.text if note else None,
        "pressure_note_term_id": note.term_id if note else None,
        "pressure_note_basis": note.basis if note else None,
        "pressure_note_source": note.source if note else None,
    }


@app.get("/fishdex")
def get_fishdex(request: Request, user: UserContext = Depends(get_user_context)):
    """Return real caught-species + regional pool data for the My FishDex screen.

    The regional pool is the user's home jurisdiction; a user with none stored
    gets the deploy's default.
    """
    from src.services.fishdex import get_fishdex_data
    from src.storage.database import get_db

    db = get_db()
    try:
        stored = get_user_home(db, user.user_id)
        jurisdiction = (stored[1] if stored else None) or default_jurisdiction()
        return get_fishdex_data(db, user.user_id, jurisdiction=jurisdiction)
    except Exception as e:
        raise _internal_error(request, e) from e


# --- Start a collection from photos the angler chooses ---
#
# One photo per request, so the six-photo trip limit and the request-size caps stay as
# they are. Nothing becomes a catch until POST .../commit; cancel removes every copy.


def _photo_import_region(db, user: UserContext) -> str:
    stored = get_user_home(db, user.user_id)
    return (stored[1] if stored else None) or default_jurisdiction()


@app.post("/photo-import/batches", status_code=201)
def start_photo_import(body: dict, user: UserContext = Depends(get_user_context)):
    """Open an import. Body: {"agreed": true, "use_ai": bool, "use_location": bool}.

    agreed records that the angler saw the disclosure: chosen photos are sent to this
    server and, if use_ai, to an AI service. use_location (default false) lets the
    server read GPS from the chosen photos; nothing is read without it.
    """
    from src.services.photo_import import start_batch
    from src.storage.database import get_db

    if body.get("agreed") is not True:
        raise HTTPException(status_code=400, detail="The disclosure must be agreed to first.")
    db = get_db()
    return start_batch(
        db,
        user.user_id,
        use_ai=body.get("use_ai") is True,
        use_location=body.get("use_location") is True,
        jurisdiction=_photo_import_region(db, user),
    )


@app.post("/photo-import/batches/{batch_id}/photos")
def add_photo_import_photo(
    request: Request,
    batch_id: int,
    photo: UploadFile = File(...),
    user: UserContext = Depends(get_user_context),
):
    """Add one chosen photo; returns its review item (suggestion, date, duplicate flag)."""
    from src.services.photo_import import add_photo
    from src.storage.database import get_db

    def reserve() -> str | None:
        try:
            _reserve_model_spend(user, cost=PHOTO_COST)
        except HTTPException as e:
            return f"{e.detail} Name the species yourself."
        return None

    try:
        return add_photo(get_db(), user.user_id, batch_id, photo, reserve=reserve)
    except HTTPException:
        raise
    except Exception as e:
        raise _internal_error(request, e) from e


@app.get("/photo-import/batches/{batch_id}")
def get_photo_import(batch_id: int, user: UserContext = Depends(get_user_context)):
    from src.services.photo_import import batch_json
    from src.storage.database import get_db

    return batch_json(get_db(), user.user_id, batch_id)


@app.post("/photo-import/batches/{batch_id}/commit")
def commit_photo_import(batch_id: int, body: dict, user: UserContext = Depends(get_user_context)):
    """Save the photos the angler said were theirs. Body: {"decisions": [{item_id, mine,
    species?, date?, keep_location?}]}. Anything not accepted is removed."""
    from src.services.photo_import import commit_batch
    from src.storage.database import get_db

    return commit_batch(get_db(), user.user_id, batch_id, body.get("decisions"))


@app.post("/photo-import/batches/{batch_id}/cancel")
def cancel_photo_import(batch_id: int, user: UserContext = Depends(get_user_context)):
    from src.services.photo_import import cancel_batch
    from src.storage.database import get_db

    return cancel_batch(get_db(), user.user_id, batch_id)


@app.get("/catches/pending")
def get_pending_catches_endpoint(user: UserContext = Depends(get_user_context)):
    """Catches awaiting species confirmation — text-parsed and/or photo-vision
    suggested, not yet reviewed by the user. Drives the confirm/correct UI."""
    from src.storage.catches import get_pending_catches_for_user
    from src.storage.database import get_db

    db = get_db()
    rows = get_pending_catches_for_user(db, user.user_id)
    pending = []
    for r in rows:
        suggested = json.loads(r["suggested_species"]) if r.get("suggested_species") else []
        pending.append(
            {
                "catch_id": r["id"],
                "species": r["species"],
                "suggested_species": suggested,
                "photo_url": r.get("photo_url"),
                "created_at": r.get("created_at"),
            }
        )
    return {"pending": pending}


@app.post("/catches/{catch_id}/confirm-species")
def confirm_catch_species_endpoint(
    catch_id: int, body: dict, user: UserContext = Depends(get_user_context)
):
    """Commit the user's confirmed/corrected species for a catch.

    This is the only way a catch's species_confirmed flag becomes true — see
    the FishDex hallucination fix: nothing from the NL parser or photo vision
    is ever treated as fact without this step.
    """
    from src.storage.catches import confirm_catch_species
    from src.storage.database import get_db

    species = (body.get("species") or "").strip()
    if not species:
        raise HTTPException(status_code=400, detail="'species' field is required")

    db = get_db()
    result = confirm_catch_species(db, catch_id, user.user_id, species)
    if not result["found"]:
        raise HTTPException(status_code=404, detail="Catch not found")
    return {
        "status": "confirmed",
        "catch_id": catch_id,
        "species": species,
        # Surfaced for the end-of-session summary card: the biggest/only
        # detailed catch in a session is often still pending this exact call
        # when the card first renders, so whether it's a new personal best
        # only becomes knowable here, not at initial log-trip time.
        "is_new_pb": result["is_new_pb"],
    }


@app.post("/admin/token")
def get_admin_token(_: None = Depends(verify_api_key)):
    """Generate a fresh admin token. Protected by API key only."""

    from src.storage.database import get_db

    db = get_db()
    existing = list(db.execute("SELECT id, username FROM users WHERE id = 1").fetchall())
    if not existing:
        raise HTTPException(status_code=404, detail="Admin user (id=1) not found in the database.")

    from src.auth.auth import create_session

    token = create_session(db, 1)
    return {"token": token, "bearer": f"Bearer {token}"}


@app.get("/admin/db-stats")
def get_db_stats(_: None = Depends(verify_api_key)):
    """Diagnostic: observation table stats by source. Temporary endpoint."""
    from src.storage.database import DB_PATH, get_db

    db = get_db()
    rows = db.execute("""
        SELECT
            source,
            COUNT(*)            AS count,
            MIN(lat)            AS lat_min,
            MAX(lat)            AS lat_max,
            MIN(lng)            AS lng_min,
            MAX(lng)            AS lng_max,
            MIN(observed_on)    AS date_min,
            MAX(observed_on)    AS date_max
        FROM observations
        GROUP BY source
        ORDER BY COUNT(*) DESC
    """).fetchall()
    obs_cols = [
        "source",
        "count",
        "lat_min",
        "lat_max",
        "lng_min",
        "lng_max",
        "date_min",
        "date_max",
    ]

    gbif_rows = db.execute("""
        SELECT
            'gbif'              AS source,
            COUNT(*)            AS count,
            MIN(lat)            AS lat_min,
            MAX(lat)            AS lat_max,
            MIN(lng)            AS lng_min,
            MAX(lng)            AS lng_max,
            MIN(observed_on)    AS date_min,
            MAX(observed_on)    AS date_max
        FROM gbif_observations
    """).fetchall()
    gbif_cols = [
        "source",
        "count",
        "lat_min",
        "lat_max",
        "lng_min",
        "lng_max",
        "date_min",
        "date_max",
    ]

    return {
        "db_path": str(DB_PATH),
        "db_exists": DB_PATH.exists(),
        "data_dir_env": os.environ.get("DATA_DIR", "NOT SET"),
        "observations_by_source": [dict(zip(obs_cols, r)) for r in rows],
        "gbif_by_source": [dict(zip(gbif_cols, r)) for r in gbif_rows],
    }


@app.get("/admin/coverage-probe")
def coverage_probe(
    tables: str,
    jurisdiction: str,
    listing_table: str = "species_ranges",
    kinds: str | None = None,
    bbox: str | None = None,
    _: None = Depends(verify_api_key),
):
    """What this host's database holds, for `coverage-check --api`: row counts for the
    named tables, the listing table's rows for the jurisdiction, and the spot ids of the
    named kinds. Read-only, and reports on the file the app actually serves."""
    from src.services.coverage.probe import open_readonly, probe_connection
    from src.storage.database import DB_PATH

    box = _parse_bbox(bbox)
    conn = open_readonly(DB_PATH)
    try:
        return probe_connection(
            conn,
            source="host",
            tables=[t for t in tables.split(",") if t],
            listing_table=listing_table,
            jurisdiction=jurisdiction,
            spot_kinds=[k for k in (kinds or "").split(",") if k] or None,
            bbox=box,
        )
    finally:
        conn.close()


@app.post("/feedback", status_code=201)
def submit_feedback(body: FeedbackRequest, user: UserContext = Depends(get_user_context)):
    """Save feedback for the authenticated caller; only the operator can list it."""
    from src.storage.database import get_db
    from src.storage.feedback import create_feedback

    db = get_db()
    try:
        feedback_id = create_feedback(db, user_id=user.user_id, **body.model_dump())
        return {"id": feedback_id}
    finally:
        db.conn.close()


@app.get("/admin/dashboard")
def admin_dashboard(_: None = Depends(verify_api_key)):
    """Operator dashboard protected by X-Api-Key; see build_dashboard for response fields."""
    from src.services.admin_dashboard import build_dashboard
    from src.storage.database import get_db

    db = get_db()
    return build_dashboard(db)


@app.post("/admin/invite")
def create_invite(body: dict, user: UserContext = Depends(get_user_context)):
    """Generate an invite code. Admin only."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    from src.auth.auth import generate_invite_code
    from src.storage.database import get_db

    db = get_db()
    note = body.get("note", "")
    code = generate_invite_code(db, created_by=user.user_id, note=note)
    return {"code": code, "note": note}


@app.get("/admin/invites")
def list_invites(user: UserContext = Depends(get_user_context)):
    """List all invite codes. Admin only."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    from src.storage.database import get_db

    db = get_db()
    codes = list(db["invite_codes"].rows)
    return {"codes": codes}


@app.get("/admin/users")
def list_users(user: UserContext = Depends(get_user_context)):
    """List all users and their usage. Admin only."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    from src.storage.database import get_db

    db = get_db()
    users = list(
        db.execute("""
        SELECT u.id, u.username, u.display_name, u.role,
               u.created_at, u.last_seen_at,
               COALESCE(SUM(du.message_count), 0) as total_messages
        FROM users u
        LEFT JOIN daily_usage du ON du.user_id = u.id
        GROUP BY u.id
        ORDER BY u.id
    """).fetchall()
    )
    return {
        "users": [
            {
                "id": r[0],
                "username": r[1],
                "display_name": r[2],
                "role": r[3],
                "created_at": r[4],
                "last_seen_at": r[5],
                "total_messages": r[6],
            }
            for r in users
        ]
    }


@app.post("/ingest")
@app.post("/ingest/data")
def refuse_server_ingest(_: None = Depends(verify_api_key)):
    raise HTTPException(
        status_code=410,
        detail="Server-side ingest has been removed; run `fishbot weekly-ingest` for regional "
        "refreshes, `fishbot ingest-source <jurisdiction> <source>` for one source, or "
        "`fishbot ingest` for home-area ingestion in a separate CLI process.",
    )


@app.get("/map/segments")
def get_map_segments(
    north: float,
    south: float,
    east: float,
    west: float,
    mode: str = "balanced",
    limit: int = 300,
    user: UserContext = Depends(get_user_context),
):
    """Return stream segments within viewport bounds for explore mode."""
    from src.storage.database import get_db

    score_col = {
        "easy": "score_easy",
        "adventure": "score_adventure",
    }.get(mode, "score_balanced")

    db = get_db()
    rows = list(
        db.execute(
            f"""
        SELECT ogf_id, lat, lng, {score_col} as score,
               watercourse_name, nearest_named_stream,
               stream_order,
               is_confluence, connected_to_waterbody,
               google_maps_url, swoop_url,
               habitat_score, access_score
        FROM map_segments
        WHERE lat BETWEEN ? AND ?
          AND lng BETWEEN ? AND ?
          AND {score_col} IS NOT NULL
        ORDER BY {score_col} DESC
        LIMIT ?
    """,
            [south, north, west, east, limit],
        ).fetchall()
    )

    cols = [
        "ogf_id",
        "lat",
        "lng",
        "score",
        "watercourse_name",
        "nearest_named_stream",
        "stream_order",
        "is_confluence",
        "connected_to_waterbody",
        "google_maps_url",
        "swoop_url",
        "habitat_score",
        "access_score",
    ]
    return {
        "segments": [dict(zip(cols, r)) for r in rows],
        "count": len(rows),
        "mode": mode,
        "bounds": {"north": north, "south": south, "east": east, "west": west},
    }


@app.get("/map/stretches")
def get_map_stretches(
    jurisdiction: str | None = None,
    user: UserContext = Depends(get_user_context),
):
    """Named fishing stretches for the explore map's low-zoom level, as GeoJSON.

    Built by `make build-stretches` from data/curation/; an empty collection
    means the build has not been run against this database.
    """
    from src.services.stretches import stretches_geojson
    from src.storage.database import get_db

    return stretches_geojson(get_db(), jurisdiction)


@app.get("/map/stretches/{stretch_id}/anchors")
def get_map_stretch_anchors(stretch_id: str, user: UserContext = Depends(get_user_context)):
    """One stretch's anchors and segment lines for the explore map's zoomed level.

    Point features are confluences, dams and their tailwaters, lake mouths and
    access points; LineString features are the stretch's own segments. Built by
    `make build-stretches` (or `make build-anchors`); 404 for a stretch that has
    not been built, an empty `features` list for one built without anchors.
    """
    from src.services.stretch_anchors import stretch_anchors_geojson
    from src.storage.database import get_db

    collection = stretch_anchors_geojson(get_db(), stretch_id)
    if collection is None:
        raise HTTPException(status_code=404, detail=f"No stretch named {stretch_id!r}")
    return collection


def _parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if not bbox:
        return None
    try:
        parts = tuple(float(p) for p in bbox.split(","))
    except ValueError:
        parts = ()
    if len(parts) != 4 or not (parts[0] < parts[2] and parts[1] < parts[3]):
        raise HTTPException(status_code=422, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
    return parts


DEMO_MAX_TIER = 1
DEMO_MAX_SPAN_DEG = 1.0


def _demo_limits(user: UserContext, box, tier: int):
    """The slice of spots a signed-out demo caller may see: tier 1 only, inside one
    modest box. A missing box becomes one around home; an oversized one is shrunk
    around its centre. Signed-in callers pass through unchanged."""
    if not user.is_demo:
        return box, tier
    half = DEMO_MAX_SPAN_DEG / 2
    if box is None:
        cx, cy = demo_center()
        box = (cx - half, cy - half, cx + half, cy + half)
    else:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        box = (
            max(box[0], cx - half),
            max(box[1], cy - half),
            min(box[2], cx + half),
            min(box[3], cy + half),
        )
    return box, min(tier, DEMO_MAX_TIER)


def _parse_shape_options(
    geometry: bool, simplify: float | None, zoom: float | None
) -> tuple[float | None, float | None]:
    """Validate `simplify` (metres) and `zoom`; at most one, and neither with geometry=false."""
    from src.services.geometry_simplify import MAX_ZOOM

    if simplify is not None and (not math.isfinite(simplify) or simplify < 0):
        raise HTTPException(
            status_code=422, detail="simplify must be a distance in metres, 0 or more"
        )
    if zoom is not None and not (0 <= zoom <= MAX_ZOOM):
        raise HTTPException(status_code=422, detail=f"zoom must be between 0 and {MAX_ZOOM}")
    if simplify is not None and zoom is not None:
        raise HTTPException(status_code=422, detail="give simplify or zoom, not both")
    if not geometry and (simplify is not None or zoom is not None):
        raise HTTPException(
            status_code=422, detail="simplify and zoom thin a shape; geometry=false sends none"
        )
    return simplify, zoom


def _parse_spot_filters(
    bbox: str | None,
    kind: str | None,
    tier: int,
    species: str | None = None,
    near: str | None = None,
) -> tuple[
    tuple[float, float, float, float] | None,
    list[str] | None,
    str | None,
    tuple[float, float, float | None] | None,
]:
    from src.models.spot import SpotKind

    box = _parse_bbox(bbox)
    kinds = None
    if kind:
        kinds = [k.strip() for k in kind.split(",") if k.strip()]
        valid = set(SpotKind.__args__)
        bad = [k for k in kinds if k not in valid]
        if bad:
            raise HTTPException(
                status_code=422, detail=f"unknown kind {bad[0]!r}; one of {sorted(valid)}"
            )
    if tier not in (1, 2, 3):
        raise HTTPException(status_code=422, detail="tier must be 1, 2 or 3")
    near_t = None
    if near:
        try:
            parts = tuple(float(p.strip()) for p in near.split(","))
            if len(parts) not in (2, 3) or not all(math.isfinite(p) for p in parts):
                raise ValueError
            nlat, nlon = parts[0], parts[1]
            nr = parts[2] if len(parts) == 3 else None
            if not (-90 <= nlat <= 90 and -180 <= nlon <= 180) or (nr is not None and nr <= 0):
                raise ValueError
            near_t = (nlat, nlon, nr)
        except Exception:
            raise HTTPException(status_code=422, detail="near must be lat,lon or lat,lon,radius_km")
    return box, kinds, species, near_t


@app.get("/map/spots/labels")
def get_map_spot_labels(user: UserContext = Depends(get_demo_context)):
    """Every user-facing word the spots map shows: chips, one-liners, layer names, and the
    labelled general-reasoning paragraph per kind. The web app reads this; it hardcodes none."""
    from src.services.spot_labels import labels_payload
    from src.settings import species_at_enabled

    # `features` is how the web app learns a beta feature is switched on, so it never
    # asks a route that would answer 404.
    return {**labels_payload(), "features": {"species_at": species_at_enabled()}}


@app.get("/attributions")
def get_attributions(user: UserContext = Depends(get_demo_context)):
    """Registered and global sources with licences and links, including planned sources.

    Open to the signed-out demo:
    the credit has to be readable by anyone who can see the data."""
    from src.services.attributions import attributions_payload
    from src.storage.database import get_db

    return attributions_payload(get_db())


@app.get("/terms")
def get_terms(user: UserContext = Depends(get_user_context)):
    """The term registry: every map/habitat concept with its term_id, plain wording,
    technical wording, a factual definition and where the map gets that feature type.
    Which wording a person sees comes from GET /profile/presentation, not from here."""
    from src.services.terms import terms_payload

    return {"terms": terms_payload()}


# ── angler profile ──────────────────────────────────────────────────────────
# Every route reads the user from the token, never from the body or the path.


@app.get("/profile")
def get_profile(user: UserContext = Depends(get_user_context)):
    """The angler profile: orientation, size and small-species focus, and literacy per
    concept, each with its inferred and declared parts (value + source + weight) and the
    evidence behind it. For settings and for checking what the app has inferred."""
    from src.services.context import angler_profile
    from src.storage.database import get_db

    return angler_profile(get_db(), user_id=user.user_id).model_dump()


@app.get("/profile/presentation")
def get_profile_presentation(user: UserContext = Depends(get_user_context)):
    """Per-element prominence (0..1) and label wording mode for the map, dex, log form
    and pins. Facts are never filtered; components decide how loudly to render."""
    from src.services.context import angler_profile
    from src.services.presentation import presentation
    from src.storage.database import get_db

    return presentation(angler_profile(get_db(), user_id=user.user_id))


@app.get("/profile/questionnaire")
def get_questionnaire_answers(user: UserContext = Depends(get_user_context)):
    """The caller's current questionnaire answers, for the settings screen.

    `answers` holds only the answers that still fit the current questions (a reworded or
    removed question is asked again, not guessed); `unanswered` names the rest, which is
    every question for an account that predates the questionnaire. `version` is the
    answer version the answers were read from, or null if there is none.
    """
    from src.storage import questionnaire as answer_store
    from src.storage.database import get_db

    qs = _onboarding_questions()
    db = get_db()
    answers = qs.usable_answers(answer_store.get_answers(db, user.user_id))
    return {
        "questions_version": qs.version,
        "version": answer_store.latest_version(db, user.user_id),
        "questions": [q.model_dump() for q in qs.questions],
        "answers": answers,
        "unanswered": [q.id for q in qs.questions if q.id not in answers],
    }


@app.put("/profile/questionnaire")
def put_questionnaire_answers(body: dict, user: UserContext = Depends(get_user_context)):
    """Change questionnaire answers: {"answers": {<question id>: <answer>, ...}}, all of them,
    plus an optional "presented_order" ({<pair id>: ["a", "b"] | ["b", "a"]}: the order each
    pair was shown in, stored with its answer).

    The whole set is checked like signup (a missing or invalid answer is a 422 naming each
    question and nothing is saved) and stored as a new answer version; the earlier version
    is kept. The home the answers name replaces the user's home, and the declared style
    values they seed are updated: a pair answered A/B or Both is written as a fading
    starting value, "Not sure" removes the seed an earlier answer wrote, and a value set
    from the style sliders in Account (an override) is kept. The result says which.
    """
    from src.models.questionnaire import AnswerError
    from src.services.questionnaire import apply_answers
    from src.storage.database import get_db

    qs = _onboarding_questions()
    try:
        clean = qs.validate_answers(body.get("answers"))
        order = qs.validate_presented_order(body.get("presented_order"))
    except AnswerError as e:
        raise HTTPException(
            status_code=422,
            detail={"message": "Every question must be answered.", "problems": e.problems},
        )
    return apply_answers(get_db(), user.user_id, qs, clean, presented_order=order)


@app.post("/profile/concept-events", status_code=201)
def post_concept_event(body: dict, user: UserContext = Depends(get_user_context)):
    """Record literacy evidence: {"term_id": "confluence", "kind": "definition_opened" |
    "seen_on_map", "ref": optional id}. Folded in at the next logged session."""
    from src.storage import angler_profile as store
    from src.storage.database import get_db

    try:
        event_id = store.record_event(
            get_db(),
            user.user_id,
            str(body.get("term_id", "")),
            str(body.get("kind", "")),
            body.get("ref"),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": event_id}


@app.put("/profile/declared/{key}")
def put_declared_value(key: str, body: dict, user: UserContext = Depends(get_user_context)):
    """Write a declared value: {"value": 0..1, "weight": 0..MAX (default 3), "override": bool}.
    A questionnaire writes a starting value that fades as trips are logged; settings
    writes an override that holds until cleared. Keys: orientation, size_focus,
    micro_focus, signal:explore, concept:<term_id>."""
    from src.storage import angler_profile as store
    from src.storage.database import get_db

    try:
        value = float(body["value"])
        weight = float(body.get("weight", DECLARED_DEFAULT_WEIGHT))
        if not 0.0 <= value <= 1.0:
            raise ValueError("value must be 0..1")
        row = store.set_declared(
            get_db(), user.user_id, key, value, weight, is_override=bool(body.get("override"))
        )
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"key": key, **row.model_dump()}


@app.delete("/profile/declared/{key}")
def delete_declared_value(key: str, user: UserContext = Depends(get_user_context)):
    """Clear a declared value or override; the value goes back to behaviour alone."""
    from src.storage import angler_profile as store
    from src.storage.database import get_db

    try:
        removed = store.clear_declared(get_db(), user.user_id, key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not removed:
        raise HTTPException(status_code=404, detail="no declared value for that key")
    return {"key": key, "removed": True}


# A declared starting value counts as this many sessions of evidence.
DECLARED_DEFAULT_WEIGHT = 3.0


@app.get("/map/spots")
def get_map_spots(
    request: Request,
    bbox: str | None = None,
    kind: str | None = None,
    tier: int = 2,
    jurisdiction: str | None = None,
    species: str | None = None,
    near: str | None = None,
    new_to_me: bool = False,
    response: Response = None,
    user: UserContext = Depends(get_demo_context),
):
    """Spots for the explore map, as GeoJSON points.

    `bbox` is min_lon,min_lat,max_lon,max_lat. `kind` is one or more comma-separated
    kinds (river_mouth, creek_junction, below_dam, public_fishing, quiet_water).
    `tier` is the highest tier to include, cumulative: 1 headline spots only, 2 adds
    the normal ones (default), 3 everything. Built by `make build-spots` (and at the
    end of `make build-anchors`); an empty collection means it has not been run.
    `new_to_me=true` keeps only spots with a recorded species the caller has not caught
    (confirmed catches only) and that fits the caller's own pattern (preferred water type,
    explorer or regular; see docs/spots-api.md), and is computed for the caller alone. It
    needs a `bbox`.
    """
    from src.services.spots import spots_geojson
    from src.storage.database import get_db

    box, kinds, species_f, near_f = _parse_spot_filters(bbox, kind, tier, species, near)
    box, tier = _demo_limits(user, box, tier)
    if new_to_me:
        if user.is_demo:
            raise HTTPException(status_code=401, detail="Sign in to see spots new to you")
        if box is None:
            raise HTTPException(status_code=422, detail="new_to_me needs a bbox")
        # Per-user answer: never let a browser or proxy keep it for the next person.
        response.headers["Cache-Control"] = "private, no-store"
    result = spots_geojson(
        get_db(),
        box,
        kinds,
        tier,
        jurisdiction,
        species=species_f,
        near=near_f,
        new_to_me=new_to_me,
        user_id=user.user_id,
    )
    if not user.is_demo:
        from src.storage.exposures import record_exposure

        features = result.get("features", [])
        record_exposure(
            get_db(),
            user.user_id,
            "map_spots",
            [f["properties"]["spot_id"] for f in features],
            list(range(1, len(features) + 1)),
            getattr(request.state, "request_id", None),
        )
    return result


@app.get("/map/spots/{spot_id}")
def get_map_spot(spot_id: str, response: Response, user: UserContext = Depends(get_demo_context)):
    """One spot in full: title, structure facts, separate signals, nearby parking and
    bridges, sources, the other spots on the same river, and `card`: the four resolved
    blocks a tap reveals (why it's interesting, you might find, why fish gather here,
    getting there) with every string written. The card is the same for every user except
    its "new to you" hook and block, which come from the caller's own confirmed catches.
    404 for an unknown id."""
    from src.services.spots import get_spot_detail
    from src.storage.database import get_db

    detail = get_spot_detail(get_db(), spot_id, user.user_id)
    if detail is None or (user.is_demo and detail.get("tier", 1) > DEMO_MAX_TIER):
        raise HTTPException(status_code=404, detail=f"No spot with id {spot_id!r}")
    if user.is_demo:
        detail["more_on_this_water"] = [
            o for o in detail["more_on_this_water"] if o["tier"] <= DEMO_MAX_TIER
        ]
    # The card now depends on who is asking (the "new to you" hook), and a catch
    # confirmed a minute ago must show: no caching at all, shared or private.
    response.headers["Cache-Control"] = "private, no-store"
    return detail


@app.get("/map/species-at")
def get_map_species_at(
    response: Response,
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    user: UserContext = Depends(get_demo_context),
):
    """What fish can be here: which fish are on record on the water at this point, in two
    groups, "Here" and "Possibly here". A fish is listed only because a precise, dated
    record of it sits on the same connected water; none is listed from range or habitat
    alone, and no percentage or catch promise is given. Every string is already written.
    For a signed-in caller the fish within each group are ordered and marked by what the
    angler would find most interesting (their own catches and profile); the groups are the
    same for everyone. A point with no mapped water, inside First Nations territory, or in
    a jurisdiction with no species status file answers with `empty_key` and no fish.
    Beta: 404 unless the server sets FISHDEX_SPECIES_AT."""
    from src.services.species_at import build_species_at
    from src.settings import species_at_enabled
    from src.storage.database import get_db

    if not species_at_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    # Depends on who is asking and on a catch confirmed a minute ago: never cached.
    response.headers["Cache-Control"] = "private, no-store"
    return build_species_at(get_db(), lat, lng, user.user_id)


@app.get("/map/water-bodies")
def get_map_water_bodies(
    bbox: str | None = None,
    type: str | None = None,
    jurisdiction: str | None = None,
    fields: str | None = None,
    geometry: bool = True,
    simplify: float | None = None,
    zoom: float | None = None,
    user: UserContext = Depends(get_user_context),
):
    """The rivers, creeks and lakes spots sit on, as GeoJSON.

    `bbox` is min_lon,min_lat,max_lon,max_lat; a water body is in view when its box
    overlaps it. `type` is one or more comma-separated types (river, creek, lake, pond,
    great_lake). A river's geometry is its simplified line; a lake with no outline on
    file has `geometry: null`. Built with the spots by `make build-spots`.

    To send less: `fields` keeps only the named `properties` (comma-separated;
    `water_body_id` is always kept), `geometry=false` leaves every shape out, and
    `simplify` (metres) or `zoom` (a web-map zoom, one pixel of tolerance) thins the shapes.
    Which water bodies come back never depends on these.
    """
    from src.models.water_body import WaterBodyType
    from src.services.water_bodies import LIST_FIELDS, water_bodies_geojson
    from src.storage.database import get_db

    box = _parse_bbox(bbox)
    types = None
    if type:
        types = [t.strip() for t in type.split(",") if t.strip()]
        valid = set(WaterBodyType.__args__)
        bad = [t for t in types if t not in valid]
        if bad:
            raise HTTPException(
                status_code=422, detail=f"unknown type {bad[0]!r}; one of {sorted(valid)}"
            )
    field_list = None
    if fields:
        field_list = [f.strip() for f in fields.split(",") if f.strip()]
        bad = [f for f in field_list if f not in LIST_FIELDS]
        if bad:
            raise HTTPException(
                status_code=422, detail=f"unknown field {bad[0]!r}; one of {list(LIST_FIELDS)}"
            )
    simplify_m, zoom_f = _parse_shape_options(geometry, simplify, zoom)
    return water_bodies_geojson(
        get_db(),
        box,
        types,
        jurisdiction,
        fields=field_list,
        geometry=geometry,
        simplify_m=simplify_m,
        zoom=zoom_f,
    )


@app.get("/map/water-bodies/{water_body_id}")
def get_map_water_body(
    water_body_id: str,
    geometry: bool = True,
    simplify: float | None = None,
    zoom: float | None = None,
    user: UserContext = Depends(get_user_context),
):
    """One water body in full: name and where the name came from, its shape, the
    curated stretches it is made of, and every spot on it. 404 for an unknown id.

    `geometry=false` leaves the shape out; `simplify` (metres) or `zoom` thins it, as on
    the list. A lake outline can be megabytes, so a card that does not draw it should say so.
    """
    from src.services.water_bodies import get_water_body_detail
    from src.storage.database import get_db

    simplify_m, zoom_f = _parse_shape_options(geometry, simplify, zoom)
    detail = get_water_body_detail(
        get_db(), water_body_id, geometry=geometry, simplify_m=simplify_m, zoom=zoom_f
    )
    if detail is None:
        raise HTTPException(status_code=404, detail=f"No water body with id {water_body_id!r}")
    return detail


@app.get("/map/sections")
def get_map_sections(
    bbox: str | None = None,
    type: str | None = None,
    tier: int = 2,
    jurisdiction: str | None = None,
    response: Response = None,
    user: UserContext = Depends(get_demo_context),
):
    """The overview map's layer: one shape per river section and per lake with an outline.

    `bbox` is min_lon,min_lat,max_lon,max_lat. `type` is one or more comma-separated
    water types (river, creek, lake, pond, great_lake). Each feature carries its name,
    `kind`, `type` and `counts` of what is inside (spots by kind, shoreline and depth
    features by kind, and the caller's own weed reports). `labels` holds the lakes and
    bays with no outline: a name and a place, no shape. `tier` is the highest spot tier
    counted, as on /map/spots. Open one with GET /map/sections/{section_id}.
    """
    from src.models.water_body import WaterBodyType
    from src.services.coverage.notice import coverage_notice
    from src.services.sections import sections_geojson
    from src.storage.database import get_db

    box = _parse_bbox(bbox)
    types = None
    if type:
        types = [t.strip() for t in type.split(",") if t.strip()]
        valid = set(WaterBodyType.__args__)
        bad = [t for t in types if t not in valid]
        if bad:
            raise HTTPException(
                status_code=422, detail=f"unknown type {bad[0]!r}; one of {sorted(valid)}"
            )
    if tier not in (1, 2, 3):
        raise HTTPException(status_code=422, detail="tier must be 1, 2 or 3")
    box, tier = _demo_limits(user, box, tier)
    # The weed counts are the caller's own: never let a browser or proxy keep them for anyone else.
    response.headers["Cache-Control"] = "private, no-store"
    result = sections_geojson(
        get_db(), user.user_id, bbox=box, types=types, jurisdiction=jurisdiction, max_tier=tier
    )
    result["coverage_notice"] = (
        coverage_notice(get_db(), (box[1] + box[3]) / 2, (box[0] + box[2]) / 2) if box else None
    )
    return result


@app.get("/map/sections/{section_id}")
def get_map_section(
    section_id: str,
    response: Response,
    tier: int = 2,
    user: UserContext = Depends(get_demo_context),
):
    """One section and every point of interest in it, as pins.

    Dams and weirs (below-dam spots), places where creeks join, river mouths, public
    fishing spots, a lake's shoreline and depth features, parking, trailheads and boat
    launches near them, and the caller's own weed reports. Each pin keeps the id of the
    spot or feature it stands for. 404 for an unknown section id, and for a lake with
    no outline, which is not a section.
    """
    from src.services.sections import section_detail
    from src.storage.database import get_db

    if tier not in (1, 2, 3):
        raise HTTPException(status_code=422, detail="tier must be 1, 2 or 3")
    if user.is_demo:
        tier = min(tier, DEMO_MAX_TIER)
    detail = section_detail(get_db(), section_id, user.user_id, max_tier=tier)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"No section with id {section_id!r}")
    # The weed reports are the caller's own, so nothing here may be kept for the next person.
    response.headers["Cache-Control"] = "private, no-store"
    return detail


@app.get("/map/layers/getting-there")
def get_map_layers_getting_there(
    bbox: str | None = None,
    jurisdiction: str | None = None,
    user: UserContext = Depends(get_user_context),
):
    from src.services.spots import getting_there_geojson
    from src.storage.database import get_db

    box = _parse_bbox(bbox)
    return getting_there_geojson(get_db(), box, jurisdiction)


@app.get("/map/layers/bridges")
def get_map_layers_bridges(
    bbox: str | None = None,
    jurisdiction: str | None = None,
    user: UserContext = Depends(get_user_context),
):
    from src.services.spots import bridges_geojson
    from src.storage.database import get_db

    box = _parse_bbox(bbox)
    return bridges_geojson(get_db(), box, jurisdiction)


@app.get("/map/water-bodies/{water_body_id}/features")
def get_map_water_body_features(water_body_id: str, user: UserContext = Depends(get_user_context)):
    """A lake's shoreline features as GeoJSON: inlets, outlets, islands, points
    and peninsulas derived from its OHN outline, plus the piers, breakwaters and
    harbours OpenStreetMap maps on its shore. 404 for an unknown water body."""
    from src.services.water_bodies import water_body_features_geojson
    from src.storage.database import get_db

    out = water_body_features_geojson(get_db(), water_body_id)
    if out is None:
        raise HTTPException(status_code=404, detail=f"No water body with id {water_body_id!r}")
    return out


# --- Weed reports ---
#
# A weed edge the user saw and wrote down. Private: every route reads the user from
# the bearer token and nowhere else, and another user's report answers 404, exactly
# like one that does not exist. Nothing here returns a count, and nothing derives an
# edge from other data.


def _weed_db():
    from src.storage.database import get_db

    return get_db()


def _weed_error(exc) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


@app.get("/map/weed-reports/labels")
def get_weed_report_labels(user: UserContext = Depends(get_user_context)):
    """Every user-facing word and tolerance for weed reports, from
    src/services/weed_reports/labels.py. The web app hardcodes none of it."""
    from src.services.weed_reports.labels import labels_payload

    return labels_payload()


@app.get("/map/weed-reports/layer")
def get_weed_report_layer(
    water_body_id: str | None = None,
    bbox: str | None = None,
    user: UserContext = Depends(get_user_context),
):
    """The map layer: only the caller's own weed reports, as GeoJSON.

    Each feature is labelled "reported, not verified" and dated. `water_body_id` and
    `bbox` (min_lon,min_lat,max_lon,max_lat) narrow it. `meta` has no counts.
    """
    from src.services.weed_reports import weed_reports_geojson

    return weed_reports_geojson(_weed_db(), user.user_id, water_body_id, _parse_bbox(bbox))


@app.get("/map/weed-reports")
def list_weed_report_routes(
    water_body_id: str | None = None,
    bbox: str | None = None,
    user: UserContext = Depends(get_user_context),
):
    """The caller's own weed reports, newest sighting first, optionally for one water
    body and/or a box."""
    from src.services.weed_reports import list_weed_reports

    return list_weed_reports(_weed_db(), user.user_id, water_body_id, _parse_bbox(bbox))


@app.post("/map/weed-reports", status_code=201)
def post_weed_report(body: WeedReportCreate, user: UserContext = Depends(get_user_context)):
    """Report a weed edge: a point or a line on a water body, and the date you saw it.

    404 for an unknown water body; 422 when the position is not on or near the water
    body's drawn shape, or the water body has no shape on file to check against."""
    from src.services.weed_reports import WeedReportError, create_weed_report

    try:
        return create_weed_report(_weed_db(), user.user_id, body)
    except WeedReportError as exc:
        raise _weed_error(exc) from exc


@app.get("/map/weed-reports/{report_id}")
def get_weed_report_detail(report_id: int, user: UserContext = Depends(get_user_context)):
    """One of the caller's weed reports. 404 if it is not theirs."""
    from src.services.weed_reports import weed_report_payload

    payload = weed_report_payload(_weed_db(), user.user_id, report_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="No such weed report")
    return payload


@app.patch("/map/weed-reports/{report_id}")
def patch_weed_report(
    report_id: int, body: WeedReportUpdate, user: UserContext = Depends(get_user_context)
):
    """Change the position, date or note of one of the caller's reports. A new position is
    checked against the report's water body again. 404 if it is not theirs."""
    from src.services.weed_reports import WeedReportError, update_weed_report

    fields = {name: getattr(body, name) for name in body.model_fields_set}
    try:
        payload = update_weed_report(_weed_db(), user.user_id, report_id, fields)
    except WeedReportError as exc:
        raise _weed_error(exc) from exc
    if payload is None:
        raise HTTPException(status_code=404, detail="No such weed report")
    return payload


@app.delete("/map/weed-reports/{report_id}")
def delete_weed_report_endpoint(report_id: int, user: UserContext = Depends(get_user_context)):
    """Delete one of the caller's weed reports. 404 if it is not theirs."""
    from src.storage.weed_reports import delete_weed_report

    if not delete_weed_report(_weed_db(), user.user_id, report_id):
        raise HTTPException(status_code=404, detail="No such weed report")
    return {"deleted": report_id}


@app.get("/map/my-stops")
def get_my_stops(user: UserContext = Depends(get_user_context)):
    """Return all of the user's logged stops with coordinates for personal map mode."""
    import json

    from src.storage.database import get_db

    db = get_db()
    rows = list(
        db.execute(
            """
        SELECT st.id, st.lat, st.lng, st.photo_lat, st.photo_lng,
               st.location_name, st.location_text,
               st.species_caught, st.was_productive,
               st.technique, st.gear,
               s.date, s.date_approx,
               sc.air_temp_c, sc.pressure_hpa, sc.anomaly_flag
        FROM stops st
        JOIN sessions s ON st.session_id = s.id
        LEFT JOIN session_conditions sc ON sc.session_id = s.id
        WHERE st.user_id = ?
          AND (st.lat IS NOT NULL OR st.photo_lat IS NOT NULL)
        ORDER BY s.id DESC
    """,
            [user.user_id],
        ).fetchall()
    )

    stops = []
    for r in rows:
        lat = r[3] if r[3] is not None else r[1]  # photo_lat preferred
        lng = r[4] if r[4] is not None else r[2]  # photo_lng preferred
        if not lat:
            continue
        species = json.loads(r[7] or "[]")
        stops.append(
            {
                "stop_id": r[0],
                "lat": lat,
                "lng": lng,
                "location": r[5] or r[6] or "Unknown",
                "species": species,
                "productive": bool(r[8]),
                "technique": r[9],
                "gear": r[10],
                "date": r[11] or r[12] or "Unknown",
                "conditions": {
                    "air_temp_c": r[13],
                    "pressure_hpa": r[14],
                    "anomaly_flag": r[15],
                }
                if r[13]
                else None,
            }
        )

    return {"stops": stops, "count": len(stops)}


# --- Personal-map pins ---
#
# Every route takes the user from the bearer token and nowhere else. Another
# user's pin, stop or trip answers 404, exactly like one that does not exist,
# so a guessed id says nothing about whether it is in use.


def _pin_db():
    from src.storage.database import get_db

    return get_db()


@app.get("/pins/labels")
def get_pin_labels(user: UserContext = Depends(get_user_context)):
    """Constants and wording for the pin UI, from src/services/pins/labels.py."""
    from src.services.pins.labels import labels_payload

    return labels_payload()


@app.get("/pins/today")
def get_pins_today(
    request: Request,
    sort: TodaySort = "match",
    lat: float | None = Query(None, ge=-90, le=90),
    lng: float | None = Query(None, ge=-180, le=180),
    user: UserContext = Depends(get_user_context),
):
    """The Today view: the caller's own pins in the order they chose, each with a reason.

    sort is match, distance, last_visited or favourites. distance needs lat and
    lng (where the angler is); for the other keys they only add distance_km.
    Only sort=match looks up today's conditions, so only its rows carry a
    match. Another angler's pins and trips can never change the result.
    """
    from src.services.pins.today import today_view

    try:
        result = today_view(_pin_db(), user.user_id, sort, lat, lng)
        from src.storage.exposures import record_exposure

        rows = result.get("rows", [])
        record_exposure(
            _pin_db(),
            user.user_id,
            "pins_today",
            [row["pin_id"] for row in rows],
            [row.get("rank", i) for i, row in enumerate(rows, start=1)],
            getattr(request.state, "request_id", None),
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.get("/pins")
def get_pins(user: UserContext = Depends(get_user_context)):
    """The Personal map: the user's pins, and their located stops not yet pinned."""
    from src.services.pins import map_payload

    return map_payload(_pin_db(), user.user_id)


@app.post("/pins", status_code=201)
def post_pin(body: PinCreate, user: UserContext = Depends(get_user_context)):
    """Create a pin. from_stop_id is "Pin this spot" and links that stop."""
    from src.services.pins import create_pin, pin_detail

    db = _pin_db()
    created = create_pin(
        db,
        user.user_id,
        body.name,
        body.lat,
        body.lng,
        notes=body.notes,
        is_favourite=body.is_favourite,
        from_stop_id=body.from_stop_id,
    )
    if created is None:
        raise HTTPException(status_code=404, detail="No such stop")
    return {
        **pin_detail(db, user.user_id, created["pin_id"]),
        "inferred_stop_ids": created["inferred_stop_ids"],
    }


@app.get("/pins/{pin_id}")
def get_pin_detail(pin_id: int, user: UserContext = Depends(get_user_context)):
    """One pin: its facts, linked trips, and recalled records (marked recalled)."""
    from src.services.pins import pin_detail

    detail = pin_detail(_pin_db(), user.user_id, pin_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="No such pin")
    return detail


@app.get("/pins/{pin_id}/conditions")
def get_pin_conditions(pin_id: int, user: UserContext = Depends(get_user_context)):
    """The pin's conditions panel: one row per fact, each with source and age.

    Rows carry value, unit, source, station, distance_km, observed_at, age_s and
    stale, or an empty_reason saying why there is no value. Wording for every
    field and reason is in GET /pins/labels.
    """
    from src.services.pins.conditions import pin_conditions

    rows = pin_conditions(_pin_db(), user.user_id, pin_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="No such pin")
    return rows


@app.get("/pins/{pin_id}/match")
def get_pin_match(pin_id: int, user: UserContext = Depends(get_user_context)):
    """How today's conditions compare with the caller's own best-rated trips at this pin.

    Built only from the caller's rated trips here. With fewer than the minimum
    (see GET /pins/labels) the answer has status "hidden" and shows nothing but
    the counts: the UI shows the conditions panel alone.
    """
    from src.services.pins.match import pin_match

    match = pin_match(_pin_db(), user.user_id, pin_id)
    if match is None:
        raise HTTPException(status_code=404, detail="No such pin")
    return match


@app.patch("/pins/{pin_id}")
def patch_pin(pin_id: int, body: PinUpdate, user: UserContext = Depends(get_user_context)):
    """Rename, edit notes, or set or clear the favourite flag."""
    from src.services.pins import pin_detail
    from src.storage.pins import update_pin

    db = _pin_db()
    if not update_pin(db, user.user_id, pin_id, body.model_dump(exclude_unset=True)):
        raise HTTPException(status_code=404, detail="No such pin")
    return pin_detail(db, user.user_id, pin_id)


@app.delete("/pins/{pin_id}")
def delete_pin_endpoint(pin_id: int, user: UserContext = Depends(get_user_context)):
    """Delete a pin. Its trips are unlinked and kept; its recalled records go with it."""
    from src.storage.pins import delete_pin

    if not delete_pin(_pin_db(), user.user_id, pin_id):
        raise HTTPException(status_code=404, detail="No such pin")
    return {"deleted": pin_id}


@app.post("/pins/{pin_id}/merge")
def merge_pin(pin_id: int, body: PinMerge, user: UserContext = Depends(get_user_context)):
    """Merge this pin into into_pin_id: its trips and recalled records move there."""
    from src.services.pins import pin_detail
    from src.storage.pins import merge_pins

    db = _pin_db()
    if pin_id == body.into_pin_id:
        raise HTTPException(status_code=400, detail="A pin cannot be merged into itself")
    if not merge_pins(db, user.user_id, pin_id, body.into_pin_id):
        raise HTTPException(status_code=404, detail="No such pin")
    return pin_detail(db, user.user_id, body.into_pin_id)


@app.post("/pins/{pin_id}/links")
def link_stop_to_pin(
    pin_id: int, body: PinLinkCreate, user: UserContext = Depends(get_user_context)
):
    """Link one of the user's stops to this pin by hand (a confirmed link)."""
    from src.storage.pins import link_stop

    link = link_stop(_pin_db(), user.user_id, pin_id, body.stop_id, "confirmed")
    if link is None:
        raise HTTPException(status_code=404, detail="No such pin or stop")
    return link


@app.delete("/pins/{pin_id}/links/{stop_id}")
def unlink_stop_from_pin(pin_id: int, stop_id: int, user: UserContext = Depends(get_user_context)):
    """Undo a link. The stop and its trip are kept."""
    from src.storage.pins import unlink_stop

    if not unlink_stop(_pin_db(), user.user_id, pin_id, stop_id):
        raise HTTPException(status_code=404, detail="No such link")
    return {"unlinked": stop_id}


@app.post("/pins/{pin_id}/recalled", status_code=201)
def add_recalled(
    pin_id: int, body: RecalledVisitCreate, user: UserContext = Depends(get_user_context)
):
    """ "I've fished here before": recalled history, excluded from every statistic."""
    from src.storage.pins import add_recalled_visit

    recalled_id = add_recalled_visit(
        _pin_db(), user.user_id, pin_id, body.date_approx, body.species, body.rating
    )
    if recalled_id is None:
        raise HTTPException(status_code=404, detail="No such pin")
    return {"id": recalled_id, "pin_id": pin_id, "provenance": "recalled"}


@app.delete("/pins/{pin_id}/recalled/{recalled_id}")
def delete_recalled(pin_id: int, recalled_id: int, user: UserContext = Depends(get_user_context)):
    from src.storage.pins import delete_recalled_visit

    if not delete_recalled_visit(_pin_db(), user.user_id, pin_id, recalled_id):
        raise HTTPException(status_code=404, detail="No such recalled record")
    return {"deleted": recalled_id}


@app.get("/sessions/{session_id}")
def get_trip(session_id: int, user: UserContext = Depends(get_user_context)):
    """One trip's rating, times and reflection. 404 for a trip that is not the caller's."""
    from src.storage.pins import get_session

    trip = get_session(_pin_db(), user.user_id, session_id)
    if trip is None:
        raise HTTPException(status_code=404, detail="No such trip")
    return trip


@app.patch("/sessions/{session_id}")
def patch_session(
    session_id: int, body: SessionUpdate, user: UserContext = Depends(get_user_context)
):
    """Rate a trip, or set or correct its start and end times.

    A field left out is unchanged; null clears it. A single-pin trip's rating
    is also that pin's rating.
    """
    from datetime import datetime

    from src.storage.pins import get_session, update_session

    db = _pin_db()
    current = get_session(db, user.user_id, session_id)
    if current is None:
        raise HTTPException(status_code=404, detail="No such trip")
    fields = body.model_dump(exclude_unset=True)
    for key in ("started_at", "ended_at"):
        if fields.get(key) is not None:
            fields[key] = fields[key].isoformat()
    start = fields.get("started_at", current["started_at"])
    end = fields.get("ended_at", current["ended_at"])
    if start and end:
        try:
            ends_first = datetime.fromisoformat(end) <= datetime.fromisoformat(start)
        except (TypeError, ValueError):
            ends_first = False  # a stored legacy value we cannot compare
        if ends_first:
            raise HTTPException(status_code=400, detail="ended_at must be after started_at")
    update_session(db, user.user_id, session_id, fields)
    return get_session(db, user.user_id, session_id)


@app.put("/sessions/{session_id}/pins/{pin_id}/rating")
def put_trip_pin_rating(
    session_id: int, pin_id: int, body: TripPinRating, user: UserContext = Depends(get_user_context)
):
    """Rate one pin of a trip that covered several. null clears it."""
    from src.storage.pins import set_trip_pin_rating

    if not set_trip_pin_rating(_pin_db(), user.user_id, session_id, pin_id, body.rating):
        raise HTTPException(status_code=404, detail="That trip is not linked to that pin")
    return {"session_id": session_id, "pin_id": pin_id, "rating": body.rating}
