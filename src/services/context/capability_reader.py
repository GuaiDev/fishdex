"""Reads the typed capability profile from a person's newest questionnaire answers.

The answers are stored raw (`questionnaire_answers`, newest answer version wins). This is
the one place they become typed capabilities, so the coach, the spot recommendations and
`explore()` all read the same thing. Nothing here is cached or stored: the read is one
small query and a capability edit must apply on the next request, not after a refresh.

The mapping from an option's `value` to a number lives here, next to the reader, because
the questions file is wording and the numbers are logic. A test pins every option the
shipped questions offer to an entry below, so adding an option without saying what it
means fails a test instead of quietly becoming "unknown".
"""

import logging
from typing import Any

from sqlite_utils import Database

from src.models.capabilities import (
    AccessMode,
    CapabilityProfile,
    HomeCapability,
    OutingTimeCapability,
    TransportCapability,
    TravelCapability,
    WaterAccessCapability,
)
from src.storage import questionnaire as answer_store
from src.storage.profile import get_user_home

logger = logging.getLogger(__name__)

# Question ids this reader depends on. A question set that drops one of them leaves that
# capability `not_asked`, which is what it is.
WATER_ACCESS = "water_access"
TRANSPORT = "transport"
TRAVEL_LIMIT = "travel_limit"
OUTING_TIME = "outing_time"

# `water_access` options that are a way of fishing every day, and the one that is a way
# available now and then. "unknown" is handled by the question's own unknown flag.
_ROUTINE_ACCESS: dict[str, AccessMode] = {
    "shore": "shore",
    "wading": "wading",
    "paddlecraft": "paddlecraft",
    "boat": "boat",
}
_OCCASIONAL_ACCESS: dict[str, AccessMode] = {"borrowed": "boat"}

_TRANSPORT = {"walk", "cycle", "transit", "car", "mixed"}

# Minutes each way. "flexible" says there is no limit that matters.
_TRAVEL_MINUTES = {"m15": 15, "m30": 30, "m60": 60, "m120": 120}
_TRAVEL_UNBOUNDED = {"flexible"}

# Total minutes for the whole outing, travel included. A full day is not a limit worth
# enforcing; "it varies" is a real answer with no number to enforce.
_OUTING_MINUTES = {"h1": 60, "h1_3": 180, "h3_6": 360}
_OUTING_UNBOUNDED = {"full_day"}
_OUTING_VARIES = {"varies"}

MAPPED_OPTIONS: dict[str, frozenset[str]] = {
    WATER_ACCESS: frozenset({*_ROUTINE_ACCESS, *_OCCASIONAL_ACCESS}),
    TRANSPORT: frozenset(_TRANSPORT),
    TRAVEL_LIMIT: frozenset({*_TRAVEL_MINUTES, *_TRAVEL_UNBOUNDED}),
    OUTING_TIME: frozenset({*_OUTING_MINUTES, *_OUTING_UNBOUNDED, *_OUTING_VARIES}),
}
"""Every option value that means something other than 'Not sure yet', by question."""


def build_capabilities(db: Database, user_id: int) -> CapabilityProfile:
    """The capability profile for one user. Never raises on a missing table or answer."""
    from src.services.questionnaire import load_question_set

    version = answer_store.latest_version(db, user_id) if _has_answers_table(db) else None
    answers: dict[str, Any] = {}
    if version is not None:
        try:
            answers = load_question_set().usable_answers(
                answer_store.get_answers(db, user_id, version)
            )
        except Exception:  # noqa: BLE001
            # A broken questions file must not take the coach down, but it must not look
            # like an angler who answered nothing either: log it, and the fields below
            # stay not_asked, which is what the reader can honestly say.
            logger.warning("Could not read the questionnaire for user %s", user_id, exc_info=True)
    return CapabilityProfile(
        answer_version=version,
        water_access=_water_access(answers.get(WATER_ACCESS)),
        transport=_transport(answers.get(TRANSPORT)),
        travel_limit=_travel(answers.get(TRAVEL_LIMIT)),
        outing_time=_outing(answers.get(OUTING_TIME)),
        home=_home(db, user_id),
    )


def _has_answers_table(db: Database) -> bool:
    return answer_store.TABLE in db.table_names()


def _water_access(raw: Any) -> WaterAccessCapability:
    if not isinstance(raw, list):
        return WaterAccessCapability(state="not_asked")
    routine = [_ROUTINE_ACCESS[v] for v in raw if v in _ROUTINE_ACCESS]
    occasional = [m for v in raw if (m := _OCCASIONAL_ACCESS.get(v)) is not None]
    if not routine and not occasional:
        return WaterAccessCapability(state="unknown")
    return WaterAccessCapability(
        state="known",
        routine=list(dict.fromkeys(routine)),
        occasional=[m for m in dict.fromkeys(occasional) if m not in routine],
    )


def _transport(raw: Any) -> TransportCapability:
    if raw is None:
        return TransportCapability(state="not_asked")
    if raw in _TRANSPORT:
        return TransportCapability(state="known", mode=raw)
    return TransportCapability(state="unknown")


def _travel(raw: Any) -> TravelCapability:
    if raw is None:
        return TravelCapability(state="not_asked")
    if raw in _TRAVEL_MINUTES:
        return TravelCapability(state="known", one_way_minutes=_TRAVEL_MINUTES[raw])
    if raw in _TRAVEL_UNBOUNDED:
        return TravelCapability(state="unbounded")
    return TravelCapability(state="unknown")


def _outing(raw: Any) -> OutingTimeCapability:
    if raw is None:
        return OutingTimeCapability(state="not_asked")
    if raw in _OUTING_MINUTES:
        return OutingTimeCapability(state="known", total_minutes=_OUTING_MINUTES[raw])
    if raw in _OUTING_UNBOUNDED:
        return OutingTimeCapability(state="unbounded")
    if raw in _OUTING_VARIES:
        return OutingTimeCapability(state="varies")
    return OutingTimeCapability(state="unknown")


def _home(db: Database, user_id: int) -> HomeCapability:
    """Where they start, from the home the account holds (set by the questionnaire's
    starting-area answer or edited since): the account's home is the single truth."""
    stored = get_user_home(db, user_id)
    if stored is None:
        return HomeCapability(state="unknown")
    home, jurisdiction = stored
    if home is None:
        return HomeCapability(state="unknown")
    return HomeCapability(
        state="known", name=home.name or None, lat=home.lat, lng=home.lng, jurisdiction=jurisdiction
    )
