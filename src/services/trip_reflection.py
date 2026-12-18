"""Trip reflection: "what this outing tells us".

After a trip is logged, one model call reads only context-layer material and
says what the outing most likely means. The material is the trip's own
conditions snapshot, what is recorded within the card radius, this angler's
earlier visits to the same water, the season, and the angler style. All of it
is rendered by `context/render.py`; nothing here builds prompt text from rows.

The model is a writer, not a source. It may say what the facts above suggest
and must name the label of each fact it leans on. It may not promise a catch,
claim certainty, or treat a blank as a failure.

`reflect_on_session` never raises. A failed reflection leaves the trip saved
and returns None, and the failure is logged at WARNING: a reflection that
quietly never arrives reads as a feature nobody uses.
"""

import json
import logging
from datetime import date as date_type

from sqlite_utils import Database

from src import llm
from src.models.context import ContextField, EmptyReason
from src.models.trip import OutingFacts, OutingStop
from src.services.context import angler_profile, describe
from src.services.context.render import (
    render_angler_style,
    render_outing,
    render_place_context,
    render_prior_visits,
)
from src.services.spot_card import CARD_RADIUS_KM

logger = logging.getLogger(__name__)

# Enough for a short paragraph or two. A longer reflection is a worse one.
_MAX_TOKENS = 450

# Stops past this many are left out of the prompt: a day on one river can log a
# dozen, and the reflection is about the outing, not each cast.
_MAX_STOPS = 3

_SEASONS = {
    12: "winter", 1: "winter", 2: "winter",
    3: "spring", 4: "spring", 5: "spring",
    6: "summer", 7: "summer", 8: "summer",
    9: "fall", 10: "fall", 11: "fall",
}  # fmt: skip

_RULES = """You write the short "what this outing tells us" note shown to an angler right \
after they log a trip. You work only from the facts in the message.

Rules you must follow:

- Every fact carries a label in square brackets: [your log], [calendar, from the \
trip date], or a named source such as a gauge, a survey, iNaturalist or GBIF. Name \
the label of each fact you lean on, in plain words ("your log shows...", \
"iNaturalist records within 2 km list..."). Do not state a fact that has no label.
- Use "likely reasons" wording: "a likely reason", "this may be", "one possible \
reading". The facts are a few points, never proof. Never claim certainty and never \
say what "caused" an outcome.
- Never promise, predict or imply a catch, a size, or better results next time. Do \
not write "catch more", "you will catch", "next time you'll", or suggest the angler \
should have done something differently.
- A blank is information, not a failure. If the stop was a blank at a water with no \
earlier visits in the facts, call it a first look at that water: the angler now knows \
one reading of it. If it was a blank at a water with earlier visits, compare it with \
those visits using the numbers shown, and say plainly when the comparison is thin.
- A condition marked "(none: ...)" is a gap with a reason. Say which gap it is when it \
matters; do not guess the value. Do not treat "recorded within 2 km" as proof a species \
is in the exact water the angler fished.
- Records show where people have looked and reported, as much as where fish are. Say \
"recorded" rather than "present", and never use how many records exist as a measure of \
how good the water is.
- General ecology applied to the conditions shown is fine, as a labeled "reasoning, no \
source" remark. Do not invent trips, species, conditions or records that are not shown.
- If a species is marked as protected or at risk, do not suggest targeting it.
- The angler style block shapes emphasis only. If it says the style is not known, do not \
assume one.
- Plain words, no jargon, 80 to 160 words, no headings, no bullet lists."""


def season_for(date_text: str | None) -> str | None:
    """Ontario's four seasons by calendar month, from an ISO date, else None."""
    if not date_text:
        return None
    try:
        return _SEASONS[date_type.fromisoformat(date_text[:10]).month]
    except (ValueError, KeyError):
        return None


def _load_species(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(s) for s in value] if isinstance(value, list) else []


def _gap(reason: EmptyReason) -> ContextField:
    return ContextField.empty(reason)


def _conditions_fields(row: dict | None) -> dict[str, ContextField]:
    """The stored snapshot as sourced fields. A value it lacks is a gap with a reason."""
    if row is None:
        # No snapshot row at all: the enrichment never stored one for this trip.
        return {
            "conditions snapshot": _gap(EmptyReason.FIELD_NOT_POPULATED_BY_SOURCE),
        }

    taken = (
        f"snapshot stored when this trip was logged ({row.get('enrichment_source') or 'unknown'})"
    )

    def snap(key: str, unit: str = "") -> ContextField:
        value = row.get(key)
        if value is None:
            return _gap(EmptyReason.FIELD_NOT_POPULATED_BY_SOURCE)
        return ContextField.recorded(f"{value}{unit}", source=taken)

    out: dict[str, ContextField] = {
        "air temp": snap("air_temp_c", " C"),
        "pressure": snap("pressure_hpa", " hPa"),
        "wind": snap("wind_speed_kmh", " km/h"),
        "rain that day": snap("precip_mm", " mm"),
    }
    if row.get("days_since_rain") is not None:
        out["days since rain"] = ContextField.recorded(row["days_since_rain"], source=taken)

    if row.get("water_temp_c") is None:
        out["water temp"] = _gap(EmptyReason.NO_LIVE_SOURCE)
    else:
        out["water temp"] = ContextField.recorded(
            f"{row['water_temp_c']} C",
            source="Ontario water quality sample",
            station=row.get("pwqmn_station_name"),
            distance_km=row.get("pwqmn_station_dist_km"),
            observed_at=row.get("pwqmn_sampled_at"),
        )

    for key, label, unit in (("flow_cms", "flow", " m3/s"), ("level_m", "water level", " m")):
        if row.get(key) is None:
            out[label] = _gap(EmptyReason.SOURCE_DOES_NOT_COVER_AREA)
        else:
            out[label] = ContextField.recorded(
                f"{row[key]}{unit}",
                source="Water Survey of Canada gauge",
                station=row.get("gauge_station_name"),
                distance_km=row.get("gauge_dist_km"),
                observed_at=row.get("gauge_observed_at"),
            )
    if row.get("anomaly_flag"):
        out["unusual for the season"] = ContextField.recorded(row["anomaly_flag"], source=taken)
    return out


def _load_outing(db: Database, session_id: int, user_id: int) -> OutingFacts | None:
    """The logged outing, scoped to its owner. None when the trip is not theirs."""
    srow = db.execute(
        "SELECT date, date_approx FROM sessions WHERE id = ? AND user_id = ?",
        [session_id, user_id],
    ).fetchone()
    if srow is None:
        return None
    date_text = srow[0] or srow[1]

    stops = [
        OutingStop(
            name=r[0] or r[1],
            lat=r[2],
            lng=r[3],
            was_productive=bool(r[4]),
            species_caught=_load_species(r[5]),
            technique=r[6],
        )
        for r in db.execute(
            "SELECT location_name, location_text, lat, lng, was_productive, species_caught, "
            "technique FROM stops WHERE session_id = ? AND user_id = ? ORDER BY id",
            [session_id, user_id],
        ).fetchall()
    ]

    cursor = db.execute(
        "SELECT * FROM session_conditions WHERE session_id = ? AND user_id = ?",
        [session_id, user_id],
    )
    names = [c[0] for c in cursor.description]
    crow = cursor.fetchone()
    snapshot = dict(zip(names, crow, strict=True)) if crow else None

    return OutingFacts(
        session_id=session_id,
        date=str(date_text) if date_text else None,
        season=(snapshot or {}).get("season") or season_for(str(date_text) if date_text else None),
        time_of_day=(snapshot or {}).get("time_of_day"),
        stops=stops,
        conditions=_conditions_fields(snapshot),
    )


def build_reflection_prompt(db: Database, session_id: int, user_id: int) -> str | None:
    """The facts message for one trip, rendered through the context layer.

    None when the trip is not this user's. Split from the model call so the
    prompt can be read and tested without one.
    """
    outing = _load_outing(db, session_id, user_id)
    if outing is None:
        return None

    blocks = [render_outing(outing)]
    located = [s for s in outing.stops if s.lat is not None and s.lng is not None]
    for stop in located[:_MAX_STOPS]:
        # The trip itself is left out of both the records and the history, so a
        # blank is compared with the visits before it and a catch is not
        # counted as evidence for the water it came from.
        ctx = describe(
            db,
            lat=stop.lat,
            lng=stop.lng,
            radius_km=CARD_RADIUS_KM,
            caller="reflection",
            user_id=user_id,
            exclude_session_id=session_id,
        )
        if ctx is None:
            blocks.append(
                f"### {stop.name or 'A stop'}\n- (none: this stop's place could not be resolved)"
            )
            continue
        history = ctx.history
        ctx.history = None
        blocks.append(render_place_context(ctx))
        blocks.append(render_prior_visits(history))
    for stop in outing.stops:
        if stop.lat is None or stop.lng is None:
            blocks.append(
                f"### {stop.name or 'A stop'}\n"
                "- (none: this stop has no coordinates, so no records or earlier visits "
                "could be matched to it)"
            )
    blocks.append(render_angler_style(angler_profile(db, user_id=user_id)))
    return "\n\n".join(b for b in blocks if b)


def reflect_on_session(db: Database, session_id: int, *, user_id: int) -> str | None:
    """Write, store and return the reflection for a logged trip, or None.

    Never raises. The model call is charged to the caller's own reservation (the
    /log-trip request's), so nothing here reserves anything. Any failure, an
    empty reply included, is logged at WARNING and returns None, leaving the trip
    exactly as it was logged.
    """
    try:
        facts = build_reflection_prompt(db, session_id, user_id)
        if facts is None:
            logger.warning("no reflection: trip %s is not user %s's", session_id, user_id)
            return None
        resp = llm.complete(
            "coaching",
            caller="trip_reflection",
            user_id=user_id,
            max_tokens=_MAX_TOKENS,
            system=_RULES,
            messages=[{"role": "user", "content": facts}],
        )
        text = resp.content[0].text.strip()
        if not text:
            logger.warning("empty reflection from the model for trip %s", session_id)
            return None
        with db.conn:
            db.execute(
                "UPDATE sessions SET reflection = ? WHERE id = ? AND user_id = ?",
                [text, session_id, user_id],
            )
        return text
    except Exception:  # noqa: BLE001 - a logged trip must never fail over its reflection
        logger.warning(
            "could not write the reflection for trip %s (user %s); the trip is saved without one",
            session_id,
            user_id,
            exc_info=True,
        )
        return None
