"""Place search for the starting-area question: a name in, places out.

The one service the API calls; the Nominatim adapter is reached only through here. It
adds the rules that belong to the product and not to the source: how a query is
accepted, and that a lookup which is already cached costs nothing.
"""

import importlib

from src.models.place_search import PlaceHit

# "global" is a Python keyword, so the adapter is reached through importlib.
_geocode = importlib.import_module("src.ingest.global.geocode")

PlaceSearchUnavailable = _geocode.PlaceSearchUnavailable

MIN_QUERY_CHARS = 3
MAX_QUERY_CHARS = 100


class BadQuery(ValueError):
    """The text cannot be searched for. The message is safe to show the person."""


def clean_query(query: object) -> str:
    """The query to search for, or BadQuery. No place is ever invented from nothing."""
    if not isinstance(query, str):
        raise BadQuery("Type a town, lake or river to search for.")
    text = " ".join(query.split())
    if len(text) < MIN_QUERY_CHARS:
        raise BadQuery(f"Type at least {MIN_QUERY_CHARS} letters to search.")
    if len(text) > MAX_QUERY_CHARS:
        raise BadQuery(f"That is too long to search for (limit {MAX_QUERY_CHARS} characters).")
    if any(not c.isprintable() for c in text):
        raise BadQuery("Use letters and numbers only.")
    return text


def cached(query: str) -> list[PlaceHit] | None:
    """The answer already held for this query, or None. Never calls out."""
    return _geocode.cached_search(query)


def lookup(query: str) -> list[PlaceHit]:
    """Ask the place search (and remember the answer). Raises PlaceSearchUnavailable."""
    return _geocode.live_search(query)
