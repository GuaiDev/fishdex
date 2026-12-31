"""Place search for the starting-area question: cached, polite to the source, rate-limited.

The Nominatim responses in tests/fixtures were recorded from the live service; nothing
here calls the network.
"""

import importlib
import json
import shutil
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import src.api.main as api_main
import src.storage.database as database
from src.api.rate_limit import SlidingWindowLimiter
from src.services import place_search

geocode = importlib.import_module("src.ingest.global.geocode")

FIXTURES = Path("tests/fixtures")
OAKVILLE_RAW = json.loads((FIXTURES / "nominatim_oakville.json").read_text())
EMPTY_RAW = json.loads((FIXTURES / "nominatim_empty.json").read_text())


class FakeNominatim:
    """Stands in for the HTTP call and records what was asked."""

    def __init__(self, answer=None, error=None):
        self.answer = OAKVILLE_RAW if answer is None else answer
        self.error = error
        self.calls: list[dict] = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        if self.error:
            raise self.error
        request = httpx.Request("GET", url)
        return httpx.Response(200, json=self.answer, request=request)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """A private cache directory and no waiting between live requests."""
    monkeypatch.setattr(geocode, "CACHE_DIR", tmp_path / "nominatim")
    monkeypatch.setattr(geocode, "MIN_INTERVAL_S", 0.0)


@pytest.fixture
def upstream(monkeypatch):
    fake = FakeNominatim()
    monkeypatch.setattr(geocode.httpx, "get", fake)
    return fake


# ── the adapter ──────────────────────────────────────────────────────────────


def test_a_name_search_returns_places_with_the_region_to_confirm(upstream):
    hits = geocode.search_places("Oakville")
    assert hits[0].name == "Oakville"
    assert hits[0].label == "Oakville, Halton Region, Ontario, Canada"
    assert (round(hits[0].lat, 2), round(hits[0].lng, 2)) == (43.45, -79.67)
    # Two towns of one name can be told apart by the region in the label.
    assert len({h.label for h in hits}) == len(hits) > 1
    assert any("Iowa" in h.label for h in hits)


def test_the_search_is_region_generic_and_adds_no_country(upstream):
    geocode.search_places("Oakville")
    q = upstream.calls[0]["params"]["q"]
    assert q == "Oakville"
    assert "Ontario" not in q and "Canada" not in q


def test_a_polite_user_agent_is_sent(upstream):
    geocode.search_places("Oakville")
    assert "fishdex" in upstream.calls[0]["headers"]["User-Agent"].lower()


def test_a_place_looked_up_once_is_never_asked_again(upstream):
    first = geocode.search_places("Oakville")
    second = geocode.search_places("Oakville")
    assert [h.label for h in first] == [h.label for h in second]
    assert len(upstream.calls) == 1


def test_case_and_spacing_are_one_lookup(upstream):
    geocode.search_places("Lake  Simcoe")
    geocode.search_places("  lake simcoe ")
    assert len(upstream.calls) == 1


def test_no_such_place_is_a_real_answer_and_is_cached(monkeypatch):
    fake = FakeNominatim(answer=EMPTY_RAW)
    monkeypatch.setattr(geocode.httpx, "get", fake)
    assert geocode.search_places("zzqxjvk") == []
    assert geocode.search_places("zzqxjvk") == []
    assert len(fake.calls) == 1


def test_an_outage_is_not_cached_and_does_not_look_like_no_such_place(monkeypatch):
    down = FakeNominatim(error=httpx.ConnectError("no route"))
    monkeypatch.setattr(geocode.httpx, "get", down)
    with pytest.raises(geocode.PlaceSearchUnavailable):
        geocode.search_places("Oakville")
    assert geocode.cached_search("Oakville") is None
    up = FakeNominatim()
    monkeypatch.setattr(geocode.httpx, "get", up)
    assert geocode.search_places("Oakville")  # the next try asks again
    assert len(up.calls) == 1


def test_an_answer_that_is_not_a_list_is_unavailable_not_empty(monkeypatch):
    monkeypatch.setattr(geocode.httpx, "get", FakeNominatim(answer={"error": "limit"}))
    with pytest.raises(geocode.PlaceSearchUnavailable):
        geocode.search_places("Oakville")


def test_an_old_answer_is_asked_again(upstream):
    geocode.search_places("Oakville")
    path = geocode._cache_file("Oakville")
    old = time.time() - geocode.TTL_FOUND - 10
    import os

    os.utime(path, (old, old))
    assert geocode.cached_search("Oakville") is None
    geocode.search_places("Oakville")
    assert len(upstream.calls) == 2


def test_a_cache_that_cannot_be_written_is_reported_not_silent(monkeypatch, upstream, caplog):
    monkeypatch.setattr(geocode, "CACHE_DIR", Path("/proc/not-writable/nominatim"))
    with caplog.at_level("WARNING"):
        hits = geocode.search_places("Oakville")
    assert hits  # the person still gets their answer
    assert "Could not write the place search cache" in caplog.text


def test_live_requests_are_spaced_at_least_a_second_apart(monkeypatch, upstream):
    monkeypatch.setattr(geocode, "MIN_INTERVAL_S", 1.1)
    slept: list[float] = []
    monkeypatch.setattr(geocode.time, "sleep", slept.append)
    geocode.search_places("Oakville")
    geocode.search_places("Burlington")  # a second live lookup straight after
    assert slept and 0 < slept[-1] <= 1.1


def test_a_result_with_no_point_or_a_repeated_label_is_not_offered():
    raw = [
        {"display_name": "Nowhere"},
        {"display_name": "Lake A, X", "lat": "44", "lon": "-79"},
        {"display_name": "Lake A, X", "lat": "44.1", "lon": "-79.1"},
        {"display_name": "Bad, Y", "lat": "north", "lon": "-79"},
    ]
    assert [h.label for h in geocode.parse_results(raw)] == ["Lake A, X"]


# ── what may be searched for ─────────────────────────────────────────────────


def test_only_sensible_text_is_searched():
    assert place_search.clean_query("  Lake   Simcoe ") == "Lake Simcoe"
    for bad in ("", "  ", "ab", "x" * 101, "bad\x00text", None, 12):
        with pytest.raises(place_search.BadQuery):
            place_search.clean_query(bad)


# ── the limiter ──────────────────────────────────────────────────────────────


def test_a_window_allows_its_limit_then_refuses_with_a_wait():
    now = [0.0]
    lim = SlidingWindowLimiter(limit=2, window_s=10, clock=lambda: now[0])
    assert lim.allow("a") == (True, 0)
    assert lim.allow("a") == (True, 0)
    ok, wait = lim.allow("a")
    assert not ok and 1 <= wait <= 10
    now[0] = 10.5
    assert lim.allow("a") == (True, 0)  # the window moved on


def test_being_refused_does_not_extend_the_wait():
    now = [0.0]
    lim = SlidingWindowLimiter(limit=1, window_s=10, clock=lambda: now[0])
    lim.allow("a")
    for t in (1, 2, 3, 4):
        now[0] = t
        assert lim.allow("a")[0] is False
    now[0] = 10.1
    assert lim.allow("a")[0] is True


def test_one_client_does_not_use_up_anothers_allowance():
    lim = SlidingWindowLimiter(limit=1, window_s=10)
    assert lim.allow("a")[0] and not lim.allow("a")[0]
    assert lim.allow("b")[0]


def test_the_limiter_cannot_grow_without_bound(monkeypatch):
    monkeypatch.setattr("src.api.rate_limit.MAX_KEYS", 3)
    lim = SlidingWindowLimiter(limit=1, window_s=100)
    for i in range(10):
        lim.allow(f"client{i}")
    assert len(lim._events) <= 3


# ── the endpoint ─────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path, monkeypatch, migrated_template_db):
    shutil.copy(migrated_template_db, tmp_path / "api.db")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "api.db")
    monkeypatch.setattr(api_main.app, "dependency_overrides", {})
    monkeypatch.setattr(api_main, "_place_search_per_client", SlidingWindowLimiter(3, 300))
    monkeypatch.setattr(api_main, "_place_search_upstream", SlidingWindowLimiter(100, 60))
    return TestClient(api_main.app)


def test_the_search_is_public_a_person_without_an_account_can_use_it(client, upstream):
    r = client.get("/places/search", params={"q": "Oakville"})  # no token
    assert r.status_code == 200
    body = r.json()
    assert body["query"] == "Oakville"
    assert body["results"][0]["label"] == "Oakville, Halton Region, Ontario, Canada"
    assert set(body["results"][0]) == {"name", "label", "lat", "lng", "kind"}
    assert "OpenStreetMap" in body["attribution"]
    assert "max-age" in r.headers["cache-control"]


def test_text_that_cannot_be_searched_is_a_400_and_costs_no_allowance(client, upstream):
    for q in ("", "ab", "x" * 200):
        assert client.get("/places/search", params={"q": q}).status_code == 400
    assert upstream.calls == []
    assert client.get("/places/search", params={"q": "Oakville"}).status_code == 200


def test_asking_too_often_is_a_429_with_when_to_try_again(client, upstream):
    for q in ("one town", "two town", "three town"):
        assert client.get("/places/search", params={"q": q}).status_code == 200
    r = client.get("/places/search", params={"q": "four town"})
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) >= 1
    assert "tap the map" in r.json()["detail"]
    assert len(upstream.calls) == 3  # the refused one never reached the source


def test_each_client_has_their_own_allowance(client, upstream):
    for _ in range(3):
        client.get("/places/search", params={"q": "Oakville"}, headers={"fly-client-ip": "1.1.1.1"})
    assert (
        client.get(
            "/places/search", params={"q": "Oakville"}, headers={"fly-client-ip": "1.1.1.1"}
        ).status_code
        == 429
    )
    assert (
        client.get(
            "/places/search", params={"q": "Oakville"}, headers={"fly-client-ip": "2.2.2.2"}
        ).status_code
        == 200
    )


def test_the_upstream_allowance_counts_lookups_that_leave_not_answers_already_held(
    client, upstream, monkeypatch
):
    """Two new places use the shared upstream allowance; a repeat of either costs none."""
    monkeypatch.setattr(api_main, "_place_search_per_client", SlidingWindowLimiter(50, 300))
    monkeypatch.setattr(api_main, "_place_search_upstream", SlidingWindowLimiter(2, 60))
    assert client.get("/places/search", params={"q": "Oakville"}).status_code == 200
    assert client.get("/places/search", params={"q": "Burlington"}).status_code == 200
    for _ in range(5):  # held answers: no upstream cost at all
        assert client.get("/places/search", params={"q": "oakville"}).status_code == 200
    busy = client.get("/places/search", params={"q": "Hamilton"})
    assert busy.status_code == 429 and "busy" in busy.json()["detail"]
    assert len(upstream.calls) == 2  # the third never left


def test_when_the_lookup_service_is_down_the_person_is_told_what_else_they_can_do(
    client, monkeypatch
):
    monkeypatch.setattr(geocode.httpx, "get", FakeNominatim(error=httpx.ConnectError("no route")))
    r = client.get("/places/search", params={"q": "Oakville"})
    assert r.status_code == 503
    assert "Not sure" in r.json()["detail"]


def test_no_such_place_is_a_200_with_nothing_to_choose(client, monkeypatch):
    monkeypatch.setattr(geocode.httpx, "get", FakeNominatim(answer=EMPTY_RAW))
    r = client.get("/places/search", params={"q": "zzqxjvk"})
    assert r.status_code == 200 and r.json()["results"] == []
