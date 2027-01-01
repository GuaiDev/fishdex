"""Starting a collection from chosen photos: metadata, duplicates, review, commit, cancel."""

import io
import random
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from src.api.main import app
from src.services import photo_import, photo_storage
from src.services.photo_metadata import read_metadata

client = TestClient(app)
POOL = ["Creek Chub", "Smallmouth Bass", "Rainbow Darter"]


def jpeg(
    seed: int = 0, *, taken: str | None = None, gps: tuple[float, float] | None = None
) -> bytes:
    """A small unique JPEG, optionally with a capture time and GPS in its EXIF."""
    img = Image.new("RGB", (32, 32))
    rnd = random.Random(seed)
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(1024)])
    exif = Image.Exif()
    if taken:
        ifd = exif.get_ifd(0x8769)
        ifd[0x9003] = taken
    if gps:
        g = exif.get_ifd(0x8825)
        g[1], g[3] = ("N" if gps[0] >= 0 else "S"), ("E" if gps[1] >= 0 else "W")
        g[2] = (abs(gps[0]), 0.0, 0.0)
        g[4] = (abs(gps[1]), 0.0, 0.0)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


@pytest.fixture
def world(tmp_path, monkeypatch):
    import src.storage.database as database
    from src.auth.auth import create_session
    from src.services import species_vision

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "import.db")
    monkeypatch.setattr(photo_storage, "PHOTOS_DIR", tmp_path / "photos")
    calls = []

    def fake_suggest(photo_bytes, candidates, media_type="image/jpeg", *, user_id):
        calls.append(user_id)
        return {
            "screened": True,
            "candidates": [{"species": "Creek Chub", "confidence": "high"}],
            "unresolved": False,
            "shows_fish": True,
            "note": "barbels",
        }

    monkeypatch.setattr(species_vision, "suggest_species_from_photo", fake_suggest)
    monkeypatch.setattr(species_vision, "get_region_candidate_species", lambda db, j="CA-ON": POOL)
    monkeypatch.setattr(species_vision, "annotate_conservation", lambda db, s: s)
    db = database.get_db()
    ids = [db["users"].insert({"username": n}).last_pk for n in ("angler", "other")]
    heads = [{"Authorization": f"Bearer {create_session(db, i)}"} for i in ids]
    yield {
        "db": db,
        "user": ids[0],
        "head": heads[0],
        "other": heads[1],
        "calls": calls,
        "tmp": tmp_path,
    }
    db.conn.close()


def start(w, *, use_ai=True, use_location=False, head=None):
    r = client.post(
        "/photo-import/batches",
        json={"agreed": True, "use_ai": use_ai, "use_location": use_location},
        headers=head or w["head"],
    )
    assert r.status_code == 201, r.text
    return r.json()["batch_id"]


def upload(w, batch, data, head=None):
    return client.post(
        f"/photo-import/batches/{batch}/photos",
        files={"photo": ("p.jpg", data, "image/jpeg")},
        headers=head or w["head"],
    )


def commit(w, batch, decisions):
    return client.post(
        f"/photo-import/batches/{batch}/commit", json={"decisions": decisions}, headers=w["head"]
    )


def catches(w):
    return (
        w["db"]
        .execute(
            "SELECT species, species_confirmed, capture_date, date_precision, photo_taken_at, "
            "photo_lat, photo_lng, count, biggest_size_cm, bait, suggested_species FROM catches "
            "WHERE user_id = ? ORDER BY id",
            [w["user"]],
        )
        .fetchall()
    )


def test_disclosure_must_be_agreed(world):
    r = client.post("/photo-import/batches", json={"use_ai": True}, headers=world["head"])
    assert r.status_code == 400


def test_photo_without_exif_imports_with_unknown_date_and_no_invented_fields(world):
    batch = start(world)
    item = upload(world, batch, jpeg(1)).json()
    assert item["taken_date"] is None and item["has_location"] is False
    assert item["suggestion_state"] == "suggested"
    assert item["candidates"][0]["species"] == "Creek Chub"

    r = commit(world, batch, [{"item_id": item["id"], "mine": True, "species": "Creek Chub"}])
    assert r.status_code == 200 and r.json()["saved"] == 1
    (row,) = catches(world)
    species, confirmed, cap, prec, taken, lat, lng, count, size, bait, _ = row
    assert (species, confirmed) == ("Creek Chub", 1)
    assert cap is None and prec is None and taken is None  # unknown stays unknown
    assert lat is None and lng is None
    assert count is None and size is None and bait is None  # nothing guessed
    stop = (
        world["db"]
        .execute(
            "SELECT lat, lng, gear, technique, was_productive FROM stops WHERE user_id = ?",
            [world["user"]],
        )
        .fetchone()
    )
    assert stop == (None, None, None, None, None)


def test_capture_date_is_read_from_original_bytes_and_location_is_opt_in(world):
    data = jpeg(2, taken="2019:06:14 08:30:00", gps=(43.5, -79.7))
    # Default: location off. Coordinates are never extracted or stored.
    off = start(world, use_location=False)
    item = upload(world, off, data).json()
    assert item["taken_date"] == "2019-06-14" and item["has_location"] is False
    assert world["db"].execute(
        "SELECT lat, lng FROM photo_import_items WHERE id = ? AND user_id = ?",
        [item["id"], world["user"]],
    ).fetchone() == (None, None)
    # The stored display copy has no EXIF at all.
    stored = Path(
        world["db"]
        .execute(
            "SELECT photo_path FROM photo_import_items WHERE id = ? AND user_id = ?",
            [item["id"], world["user"]],
        )
        .fetchone()[0]
    )
    assert not Image.open(stored).getexif()
    client.post(f"/photo-import/batches/{off}/cancel", headers=world["head"])

    on = start(world, use_location=True)
    item = upload(world, on, data).json()
    assert item["has_location"] is True
    commit(
        world,
        on,
        [{"item_id": item["id"], "mine": True, "species": "Creek Chub", "keep_location": True}],
    )
    (row,) = catches(world)
    assert row[2:4] == ("2019-06-14", "day")
    assert (round(row[5], 3), round(row[6], 3)) == (43.5, -79.7)


def test_keep_location_false_drops_coordinates_even_when_read(world):
    batch = start(world, use_location=True)
    item = upload(world, batch, jpeg(3, taken="2020:07:01 10:00:00", gps=(44.0, -80.0))).json()
    commit(world, batch, [{"item_id": item["id"], "mine": True, "species": "Creek Chub"}])
    (row,) = catches(world)
    assert row[5] is None and row[6] is None


def test_date_can_be_corrected_to_month_precision_or_cleared(world):
    batch = start(world)
    a = upload(world, batch, jpeg(4, taken="2019:06:14 08:30:00")).json()
    b = upload(world, batch, jpeg(5, taken="2019:06:15 08:30:00")).json()
    r = commit(
        world,
        batch,
        [
            {"item_id": a["id"], "mine": True, "species": "Creek Chub", "date": "2018-08"},
            {"item_id": b["id"], "mine": True, "species": "Creek Chub", "date": None},
        ],
    )
    assert r.status_code == 200
    rows = catches(world)
    assert rows[0][2:4] == ("2018-08", "month")
    assert rows[1][2:5] == (None, None, None)


def test_exact_duplicates_are_detected_and_cost_nothing(world):
    data = jpeg(6)
    batch = start(world)
    first = upload(world, batch, data).json()
    again = upload(world, batch, data).json()
    assert again["state"] == "duplicate" and again["duplicate_of"] == first["id"]
    assert again["photo_url"] is None
    assert len(world["calls"]) == 1  # the model saw it once
    assert len(list((world["tmp"] / "photos").glob("*.jpg"))) == 1
    commit(world, batch, [{"item_id": first["id"], "mine": True, "species": "Creek Chub"}])

    later = start(world)
    again = upload(world, later, data).json()
    assert again["state"] == "duplicate"  # already in the collection
    assert len(world["calls"]) == 1
    assert len(catches(world)) == 1


def test_wrong_species_suggestion_can_be_corrected(world):
    batch = start(world)
    item = upload(world, batch, jpeg(7)).json()
    commit(world, batch, [{"item_id": item["id"], "mine": True, "species": "rainbow darter"}])
    (row,) = catches(world)
    assert row[0] == "Rainbow Darter" and row[1] == 1
    assert "Creek Chub" in row[10]  # what the model said is kept beside what the angler decided


def test_unknown_species_saves_nothing(world):
    batch = start(world)
    item = upload(world, batch, jpeg(8)).json()
    r = commit(world, batch, [{"item_id": item["id"], "mine": True, "species": "Unicorn Fish"}])
    assert r.status_code == 422
    assert catches(world) == []
    assert (
        client.get(f"/photo-import/batches/{batch}", headers=world["head"]).json()["state"]
        == "open"
    )


def test_not_mine_and_unlisted_photos_make_no_catch_and_lose_their_copy(world):
    batch = start(world)
    a = upload(world, batch, jpeg(9)).json()
    b = upload(world, batch, jpeg(10)).json()
    c = upload(world, batch, jpeg(11)).json()
    commit(
        world,
        batch,
        [
            {"item_id": a["id"], "mine": False},
            {"item_id": b["id"], "mine": True, "species": "Creek Chub"},
        ],
    )  # c is never answered
    assert len(catches(world)) == 1
    assert len(list((world["tmp"] / "photos").glob("*.jpg"))) == 1
    states = {
        i["id"]: i["state"]
        for i in client.get(f"/photo-import/batches/{batch}", headers=world["head"]).json()["items"]
    }
    assert states == {a["id"]: "rejected", b["id"]: "accepted", c["id"]: "rejected"}


def test_cancel_makes_no_catches_and_removes_every_copy(world):
    batch = start(world)
    for n in (12, 13):
        upload(world, batch, jpeg(n))
    assert len(list((world["tmp"] / "photos").glob("*.jpg"))) == 2
    r = client.post(f"/photo-import/batches/{batch}/cancel", headers=world["head"])
    assert r.json() == {"status": "cancelled", "photos_removed": 2}
    assert catches(world) == []
    assert list((world["tmp"] / "photos").glob("*.jpg")) == []
    assert (
        world["db"]
        .execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", [world["user"]])
        .fetchone()[0]
        == 0
    )
    assert commit(world, batch, []).status_code == 409
    assert upload(world, batch, jpeg(14)).status_code == 409


def test_unidentified_is_kept_as_a_memory_but_never_fills_the_collection(world):
    batch = start(world)
    item = upload(world, batch, jpeg(15)).json()
    r = commit(world, batch, [{"item_id": item["id"], "mine": True, "species": None}])
    assert r.json()["unidentified"] == 1
    (row,) = catches(world)
    assert row[0] == "unidentified sp." and row[1] == 0
    dex = client.get("/fishdex", headers=world["head"]).json()
    assert dex["caughtSpecies"] == []


def test_batch_is_capped_at_twenty(world):
    batch = start(world, use_ai=False)
    for n in range(photo_import.MAX_BATCH_PHOTOS):
        assert upload(world, batch, jpeg(100 + n)).status_code == 200
    assert upload(world, batch, jpeg(999)).status_code == 400


def test_manual_mode_never_calls_the_model(world):
    batch = start(world, use_ai=False)
    item = upload(world, batch, jpeg(16)).json()
    assert item["suggestion_state"] == "manual" and item["candidates"] == []
    assert world["calls"] == []
    assert (
        commit(
            world, batch, [{"item_id": item["id"], "mine": True, "species": "Smallmouth Bass"}]
        ).status_code
        == 200
    )


def test_refused_spend_still_imports_for_manual_review(world, monkeypatch):
    import src.api.main as main

    def refuse(user, cost=1):
        raise HTTPException(status_code=429, detail="Daily message limit reached.")

    monkeypatch.setattr(main, "_reserve_model_spend", refuse)
    batch = start(world)
    item = upload(world, batch, jpeg(17)).json()
    assert item["suggestion_state"] == "unavailable" and "Name the species" in item["note"]
    assert world["calls"] == []


def test_imported_catches_are_historical_evidence_not_current_activity(world):
    from src.services.context.profile import logged_sessions

    batch = start(world)
    item = upload(world, batch, jpeg(18, taken="2019:06:14 08:30:00")).json()
    commit(world, batch, [{"item_id": item["id"], "mine": True, "species": "Creek Chub"}])
    db, uid = world["db"], world["user"]
    assert (
        db.execute("SELECT origin FROM sessions WHERE user_id = ?", [uid]).fetchone()[0]
        == "photo_import"
    )
    assert logged_sessions(db, uid) == []  # not style evidence
    from src.services.context.user import build_user_layer
    from src.services.trip_enrichment import detect_proactive_patterns
    from src.services.trip_logger import get_trip_summary

    layer = build_user_layer(db, user_id=uid)
    assert (layer.total_sessions, layer.total_stops, layer.blank_rate) == (0, 0, None)
    assert "Creek Chub" not in get_trip_summary(db, user_id=uid)
    assert "2019" not in get_trip_summary(db, user_id=uid)
    from src.services.trip_enrichment import _get_all_stops_summary

    assert _get_all_stops_summary(db, user_id=uid) == []
    assert detect_proactive_patterns(db, current_session_stops=[], user_id=uid) is None
    assert client.get("/sessions", headers=world["head"]).json()["sessions"] == []  # not a trip
    creek = client.get("/fishdex", headers=world["head"]).json()["caughtSpecies"][0]
    assert creek["commonName"] == "Creek Chub"  # it does start the collection
    assert creek["isNewFind"] is False
    assert creek["firstPhotographedInImport"] is True
    assert creek["firstImportedDate"] == "2019-06-14"


def test_a_logged_catch_alongside_an_import_is_not_first_photographed_in_import(world):
    db, uid = world["db"], world["user"]
    s = db["sessions"].insert({"user_id": uid, "date": "2026-05-01"}).last_pk
    st = db["stops"].insert({"session_id": s, "user_id": uid, "location_text": "x"}).last_pk
    db["catches"].insert(
        {
            "stop_id": st,
            "session_id": s,
            "user_id": uid,
            "species": "Creek Chub",
            "species_confirmed": 1,
        }
    )
    batch = start(world)
    item = upload(world, batch, jpeg(19)).json()
    commit(world, batch, [{"item_id": item["id"], "mine": True, "species": "Creek Chub"}])
    creek = client.get("/fishdex", headers=world["head"]).json()["caughtSpecies"][0]
    assert creek["count"] == 2 and creek["importedCount"] == 1
    assert creek["firstPhotographedInImport"] is False


def test_review_photos_are_owner_only_and_gone_after_cancel(world):
    batch = start(world)
    item = upload(world, batch, jpeg(20)).json()
    url = item["photo_url"]
    assert client.get(url, headers=world["head"]).status_code == 200
    assert client.get(url, headers=world["other"]).status_code == 404
    assert client.get(url).status_code == 401
    client.post(f"/photo-import/batches/{batch}/cancel", headers=world["head"])
    assert client.get(url, headers=world["head"]).status_code == 404


def test_another_anglers_batch_is_not_found(world):
    batch = start(world)
    assert upload(world, batch, jpeg(21), head=world["other"]).status_code == 404
    assert client.get(f"/photo-import/batches/{batch}", headers=world["other"]).status_code == 404
    assert (
        client.post(f"/photo-import/batches/{batch}/cancel", headers=world["other"]).status_code
        == 404
    )


def test_metadata_reader_rejects_implausible_values():
    assert read_metadata(jpeg(1)).taken_date is None
    assert read_metadata(jpeg(1, taken="0000:00:00 00:00:00")).taken_date is None
    assert read_metadata(jpeg(1, taken="2999:01:01 00:00:00")).taken_date is None
    assert read_metadata(b"not an image") == read_metadata(jpeg(1))
    ok = read_metadata(jpeg(1, taken="2019:06:14 08:30:00", gps=(43.5, -79.7)), want_location=True)
    assert ok.taken_date == "2019-06-14" and ok.utc_offset is None  # zone never assumed
    assert ok.taken_at == "2019-06-14T08:30:00"
    assert read_metadata(jpeg(1, gps=(0.0, 0.0)), want_location=True).lat is None
    assert read_metadata(jpeg(1, gps=(43.5, -79.7))).lat is None  # not asked, not read
