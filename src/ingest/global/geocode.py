"""Place search by name: OpenStreetMap Nominatim, anywhere in the world.

Used by the starting-area question so a person without location access can still say
where they start. Region-generic on purpose: nothing here knows about Ontario or Canada,
and no country is appended to the query.

Nominatim is a free public service with a usage policy, and this adapter keeps to it:
  * a descriptive User-Agent, and no more than one request per second (`_throttle`);
  * every answer is cached on disk (an answer is good for a month; a confirmed
    empty answer for a day), so a place that has been looked up once is never asked again;
  * only a person pressing Search asks, never a keystroke, and the API rate-limits who
    may ask (`src/api/rate_limit.py`).

A failed lookup raises `PlaceSearchUnavailable` and is never cached: an outage must not
look like a place that does not exist.
"""

import hashlib
import json
import logging
import threading
import time
from pathlib import Path

import httpx

from src.models.place_search import PlaceHit

logger = logging.getLogger(__name__)

SEARCH_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "fishdex/1.0 (invite-only beta; place search for the starting-area question)"
CACHE_DIR = Path("data/cache/nominatim")
TTL_FOUND = 30 * 86_400
TTL_EMPTY = 86_400
MIN_INTERVAL_S = 1.1  # the usage policy allows one request per second
RESULT_LIMIT = 5
TIMEOUT_S = 8.0

_throttle_lock = threading.Lock()
_last_request = 0.0


class PlaceSearchUnavailable(RuntimeError):
    """The place search could not be reached or answered. Nothing was cached."""


def normalise_query(query: str) -> str:
    """The query as it is asked and as it is cached: trimmed, one space between words,
    case-folded, so 'Lake  Simcoe' and 'lake simcoe' are one lookup."""
    return " ".join(query.split()).casefold()


def _cache_file(query: str) -> Path:
    key = hashlib.sha256(f"{SEARCH_URL}|{normalise_query(query)}|{RESULT_LIMIT}".encode())
    return CACHE_DIR / f"{key.hexdigest()[:24]}.json"


def cached_search(query: str) -> list[PlaceHit] | None:
    """The cached answer for a query, or None when there is none (or it has expired).

    Never calls out. An empty list is a real, cached answer: no such place."""
    path = _cache_file(query)
    try:
        raw = json.loads(path.read_text())
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("Place search cache entry %s is unreadable; asking again", path.name)
        return None
    if age >= (TTL_FOUND if raw else TTL_EMPTY):
        return None
    return parse_results(raw)


def live_search(query: str) -> list[PlaceHit]:
    """Ask Nominatim (and cache the answer). Call `cached_search` first."""
    raw = _fetch(query)
    _store(query, raw)
    return parse_results(raw)


def search_places(query: str) -> list[PlaceHit]:
    """Places matching a name, from the cache when it has the answer."""
    hits = cached_search(query)
    return hits if hits is not None else live_search(query)


def _throttle() -> None:
    global _last_request
    with _throttle_lock:
        wait = _last_request + MIN_INTERVAL_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _fetch(query: str) -> list[dict]:
    _throttle()
    params = {
        "q": " ".join(query.split()),
        "format": "jsonv2",
        "limit": RESULT_LIMIT,
        "addressdetails": 1,
        "accept-language": "en",
    }
    try:
        response = httpx.get(
            SEARCH_URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_S
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as e:
        raise PlaceSearchUnavailable(f"Nominatim did not answer: {e}") from e
    if not isinstance(data, list):
        raise PlaceSearchUnavailable("Nominatim answered with something other than a list")
    return data


def _store(query: str, raw: list[dict]) -> None:
    """Cache an answer. A cache that cannot be written is logged at WARNING: a cache that
    always fails looks exactly like a cold one, and the symptom would be the upstream's
    rate limit."""
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_file(query).write_text(json.dumps(raw))
    except OSError:
        logger.warning("Could not write the place search cache", exc_info=True)


def parse_results(raw: list[dict]) -> list[PlaceHit]:
    """Nominatim's answer as places: one per distinct label, nothing without a point."""
    hits: list[PlaceHit] = []
    seen: set[str] = set()
    for item in raw:
        try:
            label = str(item["display_name"]).strip()
            lat, lng = float(item["lat"]), float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if not label or label in seen:
            continue
        seen.add(label)
        name = str(item.get("name") or "").strip() or label.split(",")[0].strip()
        kind = item.get("addresstype") or item.get("type")
        try:
            hits.append(
                PlaceHit(name=name, label=label, lat=lat, lng=lng, kind=str(kind) if kind else None)
            )
        except ValueError:
            continue
    return hits
