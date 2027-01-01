"""Start a collection from photos the angler chose: suggest, review, then commit.

The angler picks the photos; nothing here looks through a camera roll. One batch holds
at most MAX_BATCH_PHOTOS. Each photo is uploaded on its own request, stored as a
resized copy with no EXIF, and (when the angler chose suggestions) shown to the vision
model. Nothing becomes a catch until the angler says it was theirs and commits.

What a committed import is: partial, historical evidence. Each accepted photo becomes
one catch on its own stop, under one session marked origin='photo_import'. Unknown
date or place stays unknown, and no gear, effort, count, length or outcome is invented.
That session is excluded from current-style learning and from anything that counts
today's fishing; see HISTORICAL_ORIGIN.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlite_utils.db import Database

from src.services.photo_metadata import read_metadata
from src.services.photo_storage import read_upload, store_photo_bytes
from src.services.species_mapping import COMMON_TO_SCIENTIFIC
from src.storage import photo_import as store

logger = logging.getLogger(__name__)

MAX_BATCH_PHOTOS = 20
# Bump when the disclosure the angler agrees to changes; it is stored with each batch.
CONSENT_VERSION = "photo-import-1"
HISTORICAL_ORIGIN = "photo_import"
UNIDENTIFIED = "unidentified sp."

_DATE_FORMS = (
    (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "day"),
    (re.compile(r"^\d{4}-\d{2}$"), "month"),
    (re.compile(r"^\d{4}$"), "year"),
)


def start_batch(
    db: Database, user_id: int, *, use_ai: bool, use_location: bool, jurisdiction: str
) -> dict:
    batch_id = store.create_batch(
        db,
        user_id=user_id,
        processing_mode="ai" if use_ai else "manual",
        use_location=use_location,
        consent_version=CONSENT_VERSION,
        jurisdiction=jurisdiction,
    )
    return {"batch_id": batch_id, "max_photos": MAX_BATCH_PHOTOS}


def _open_batch(db: Database, user_id: int, batch_id: int) -> dict:
    batch = store.get_batch(db, user_id, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Import not found")
    if batch["state"] != "open":
        raise HTTPException(status_code=409, detail=f"This import is already {batch['state']}.")
    return batch


def _suggest(db: Database, path: str, user_id: int, jurisdiction: str) -> dict:
    """Ask the vision model about one stored copy. Never raises; a failure is a manual photo."""
    from src.services.species_vision import (
        annotate_conservation,
        get_region_candidate_species,
        suggest_species_from_photo,
    )

    try:
        candidates = get_region_candidate_species(db, jurisdiction)
        if not candidates:
            return {"state": "unavailable", "note": "No species list for this region yet."}
        result = suggest_species_from_photo(
            Path(path).read_bytes(), candidates, media_type="image/jpeg", user_id=user_id
        )
        result = annotate_conservation(db, result) or result
    except Exception:  # noqa: BLE001 - suggestions are optional; the photo still imports
        logger.warning("Import suggestion failed for user %s", user_id, exc_info=True)
        return {"state": "unavailable", "note": "Suggestions did not work for this photo."}
    if not result.get("screened"):
        return {"state": "unavailable", "note": "Suggestions did not work for this photo."}
    shows_fish = result.get("shows_fish")
    if result.get("candidates"):
        state = "suggested"
    elif shows_fish is False:
        state = "no_fish"
    else:
        state = "unclear"
    return {**result, "state": state, "shows_fish": shows_fish}


def add_photo(
    db: Database,
    user_id: int,
    batch_id: int,
    upload: UploadFile,
    *,
    reserve: Callable[[], str | None] | None = None,
) -> dict:
    """Take one chosen photo into an open batch and return its review item.

    reserve is called only once a photo is known to be new and is going to the model;
    it returns None when the spend was reserved, or the reason it was refused (the
    photo then imports for manual review rather than failing).
    """
    batch = _open_batch(db, user_id, batch_id)
    if len(store.list_items(db, user_id, batch_id)) >= MAX_BATCH_PHOTOS:
        raise HTTPException(
            status_code=400,
            detail=f"An import holds at most {MAX_BATCH_PHOTOS} photos. Start another for more.",
        )

    data = read_upload(upload)  # the original bytes, EXIF intact
    digest = hashlib.sha256(data).hexdigest()
    twin = store.find_duplicate(db, user_id, batch_id, digest)
    if twin is not None:
        item_id = store.insert_item(
            db,
            user_id=user_id,
            batch_id=batch_id,
            state="duplicate",
            sha256=digest,
            duplicate_of=twin,
            suggestion_state="manual",
        )
        return item_json(_item(db, user_id, batch_id, item_id), batch)

    meta = read_metadata(data, want_location=bool(batch["use_location"]))
    stored = store_photo_bytes(data)

    wants_ai = batch["processing_mode"] == "ai"
    refused = (reserve() if reserve else None) if wants_ai else None
    if wants_ai and refused is None:
        suggestion = _suggest(db, stored["path"], user_id, batch["jurisdiction"])
    elif wants_ai:
        suggestion = {"state": "unavailable", "note": refused}
    else:
        suggestion = {"state": "manual"}
    item_id = store.insert_item(
        db,
        user_id=user_id,
        batch_id=batch_id,
        state="review",
        sha256=digest,
        photo_path=stored["path"],
        photo_url=stored["url"],
        taken_at=meta.taken_at,
        taken_date=meta.taken_date,
        utc_offset=meta.utc_offset,
        lat=meta.lat,
        lng=meta.lng,
        suggestion_state=suggestion["state"],
        shows_fish=None if suggestion.get("shows_fish") is None else int(suggestion["shows_fish"]),
        suggestion=suggestion,
    )
    return item_json(_item(db, user_id, batch_id, item_id), batch)


def _item(db: Database, user_id: int, batch_id: int, item_id: int) -> dict:
    return next(i for i in store.list_items(db, user_id, batch_id) if i["id"] == item_id)


def item_json(item: dict, batch: dict) -> dict:
    """What the client may see. Coordinates appear only for a batch the angler opted into."""
    s = item.get("suggestion") or {}
    return {
        "id": item["id"],
        "state": item["state"],
        "photo_url": item["photo_url"],
        "taken_date": item["taken_date"],
        "has_location": bool(batch["use_location"]) and item["lat"] is not None,
        "suggestion_state": item["suggestion_state"],
        "shows_fish": None if item["shows_fish"] is None else bool(item["shows_fish"]),
        "candidates": s.get("candidates") or [],
        "handling_note": s.get("handling_note"),
        "note": s.get("note"),
        "duplicate_of": item["duplicate_of"],
    }


def species_options(db: Database, jurisdiction: str) -> list[str]:
    from src.services.species_vision import get_region_candidate_species

    return sorted(get_region_candidate_species(db, jurisdiction))


def batch_json(db: Database, user_id: int, batch_id: int) -> dict:
    batch = store.get_batch(db, user_id, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Import not found")
    return {
        "batch_id": batch["id"],
        "state": batch["state"],
        "mode": batch["processing_mode"],
        "use_location": bool(batch["use_location"]),
        "jurisdiction": batch["jurisdiction"],
        "max_photos": MAX_BATCH_PHOTOS,
        "items": [item_json(i, batch) for i in store.list_items(db, user_id, batch_id)],
        "species_options": species_options(db, batch["jurisdiction"]),
    }


def _delete_file(path: str | None) -> None:
    if path:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove import photo %s", path, exc_info=True)


def cancel_batch(db: Database, user_id: int, batch_id: int) -> dict:
    """Make no catches: drop every stored copy and mark the batch cancelled."""
    _open_batch(db, user_id, batch_id)
    removed = 0
    for item in store.list_items(db, user_id, batch_id):
        if item["photo_path"]:
            _delete_file(item["photo_path"])
            removed += 1
        store.set_item_state(db, user_id, item["id"], "cancelled", drop_photo=True)
    store.set_batch_state(db, user_id, batch_id, "cancelled")
    return {"status": "cancelled", "photos_removed": removed}


def parse_date(value: str) -> tuple[str, str]:
    """A user-given date as (value, precision). Day, month or year only; never in the future."""
    text = (value or "").strip()
    for pattern, precision in _DATE_FORMS:
        if pattern.match(text):
            parts = [int(p) for p in text.split("-")]
            try:
                first = date(
                    parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1
                )
            except ValueError as e:
                raise ValueError(f"'{text}' is not a real date") from e
            if first.year < 1900 or first > date.today():
                raise ValueError(f"'{text}' is not a possible catch date")
            return text, precision
    raise ValueError(f"'{text}' should look like 2019-06-14, 2019-06 or 2019")


def _resolve_species(raw: object, pool: dict[str, str]) -> str | None:
    """A species name the angler gave, as the pool's own spelling; None means unidentified."""
    name = raw.strip() if isinstance(raw, str) else ""
    if not name or name.lower().startswith("unidentified"):
        return None
    key = name.lower()
    if key in pool:
        return pool[key]
    if key in COMMON_TO_SCIENTIFIC:
        return key.title()
    raise ValueError(f"'{name}' is not a species FishDex knows")


def commit_batch(db: Database, user_id: int, batch_id: int, decisions: object) -> dict:
    """Turn the angler's accepted photos into historical catches.

    Everything is checked first and written in one transaction, so a bad decision
    saves nothing. A photo not listed, or listed with mine=false, makes no catch and
    its stored copy is removed.
    """
    from src.services.species_vision import get_region_candidate_species

    batch = _open_batch(db, user_id, batch_id)
    if not isinstance(decisions, list):
        raise HTTPException(status_code=400, detail="'decisions' must be a list")
    items = {i["id"]: i for i in store.list_items(db, user_id, batch_id)}
    pool = {n.lower(): n for n in get_region_candidate_species(db, batch["jurisdiction"])}

    accepted: list[dict] = []
    seen: set[int] = set()
    problems: list[str] = []
    for d in decisions:
        item = items.get(d.get("item_id")) if isinstance(d, dict) else None
        if item is None or item["state"] != "review" or item["id"] in seen:
            problems.append(f"Unknown photo: {d.get('item_id') if isinstance(d, dict) else d!r}")
            continue
        seen.add(item["id"])
        if d.get("mine") is not True:
            continue
        try:
            species = _resolve_species(d.get("species"), pool)
            if "date" in d:
                when = None if d["date"] in (None, "") else parse_date(str(d["date"]))
            else:
                when = (item["taken_date"], "day") if item["taken_date"] else None
        except ValueError as e:
            problems.append(f"Photo {item['id']}: {e}")
            continue
        keep_location = bool(d.get("keep_location")) and bool(batch["use_location"])
        accepted.append({"item": item, "species": species, "when": when, "loc": keep_location})
    if problems:
        raise HTTPException(
            status_code=422,
            detail={"message": "Some decisions were not valid.", "problems": problems},
        )

    session_id = None
    catch_ids: list[int] = []
    with db.conn:
        if accepted:
            session_id = db.execute(
                "INSERT INTO sessions (user_id, origin, overall_notes) VALUES (?, ?, ?)",
                [user_id, HISTORICAL_ORIGIN, "Catches imported from photos."],
            ).lastrowid
        for a in accepted:
            item, species = a["item"], a["species"]
            stop_id = db.execute(
                "INSERT INTO stops (session_id, user_id, location_text, location_method, "
                "species_caught) VALUES (?, ?, '', 'unknown', '[]')",
                [session_id, user_id],
            ).lastrowid
            candidates = (item["suggestion"] or {}).get("candidates") or []
            suggested = [
                {"species": c["species"], "source": "photo", "confidence": c.get("confidence")}
                for c in candidates
            ]
            when = a["when"]
            catch_id = db.execute(
                "INSERT INTO catches (stop_id, session_id, user_id, species, photo_path, "
                "photo_url, photo_lat, photo_lng, photo_taken_at, species_confirmed, confirmed_at, "
                "suggested_species, capture_date, date_precision, import_item_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), ?, ?, ?, ?)",
                [
                    stop_id,
                    session_id,
                    user_id,
                    species or UNIDENTIFIED,
                    item["photo_path"],
                    item["photo_url"],
                    item["lat"] if a["loc"] else None,
                    item["lng"] if a["loc"] else None,
                    item["taken_at"] if when else None,
                    # An unnamed fish stays unconfirmed so it never fills a Dex silhouette.
                    1 if species else 0,
                    json.dumps(suggested) if suggested else None,
                    when[0] if when else None,
                    when[1] if when else None,
                    item["id"],
                ],
            ).lastrowid
            catch_ids.append(catch_id)
            store.set_item_state(db, user_id, item["id"], "accepted", catch_id=catch_id)
            if not a["loc"]:
                db.execute(
                    "UPDATE photo_import_items SET lat = NULL, lng = NULL "
                    "WHERE id = ? AND user_id = ?",
                    [item["id"], user_id],
                )
        accepted_ids = {a["item"]["id"] for a in accepted}
        for item in items.values():
            if item["state"] == "review" and item["id"] not in accepted_ids:
                store.set_item_state(db, user_id, item["id"], "rejected", drop_photo=True)
        db.execute(
            "UPDATE photo_import_batches SET state = 'committed', session_id = ?, "
            "finished_at = datetime('now') WHERE id = ? AND user_id = ?",
            [session_id, batch_id, user_id],
        )
    for item in items.values():
        if item["state"] == "review" and item["id"] not in {a["item"]["id"] for a in accepted}:
            _delete_file(item["photo_path"])

    # Once for the whole batch, never per photo. Import sessions stay out of the layer's counts.
    try:
        from src.services.context import recompute_user_layer

        recompute_user_layer(db, user_id=user_id)
    except Exception:  # noqa: BLE001 - the read path rebuilds a stale layer
        logger.warning(
            "Could not recompute the derived layer after import %s", batch_id, exc_info=True
        )

    named = sorted({a["species"] for a in accepted if a["species"]})
    return {
        "status": "committed",
        "saved": len(accepted),
        "unidentified": sum(1 for a in accepted if not a["species"]),
        "species": named,
        "session_id": session_id,
    }
