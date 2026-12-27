"""Which fish an angler would find most interesting: the personal layer of "what fish can be here".

The groups themselves ("Here", "Possibly here") are the same for everyone. This layer
only does two things *inside* a group: it moves the fish this angler would care most
about to the top, and it puts a short plain reason on them. It never adds a fish,
never removes one and never moves a fish between groups, so it cannot make a record
say more than it does.

What it reads today, all of it existing:

  * the angler's own confirmed catches (the Dex): a fish they have not caught yet is a
    Dex gap. Gated like the card's "new to you" hook, because with only a few catches
    almost every fish is a gap and marking all of them says nothing.
  * the explore dial from their profile: an explorer cares more about a new fish than a
    regular does, so the dial scales how far a gap moves a fish up.
  * the micro-fishing focus from their profile: for an angler who goes after darters,
    dace, madtoms and the like, those fish move up.

THE SEAM FOR THE SIGNUP QUESTIONNAIRE AND GOALS MODEL. A new source of interest is two
small additions and nothing else changes: a field on `AnglerInterest` that carries the
new input, and a function appended to `SIGNALS` that reads it and returns an `Interest`
(or None). `rank_for_angler` does not need to know what the signal is about. A goal such
as "I want a trophy fish" or "I want to find a fish I can eat" would be one more entry,
reading `AnglerInterest.goals`, which is reserved for it and empty today.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from src.services.context.profile import MICRO_MARKERS
from src.services.new_to_you import (
    MIN_SPECIES_FOR_HOOK,
    caught_keys,
    caught_species_count,
    is_caught,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

# The explore dial's effect on a Dex gap: a gap counts for 0.5 + dial, so a pure regular
# (0.0) halves it and a pure explorer (1.0) lifts it by half. No dial reads as 0.5.
_DIAL_FLOOR = 0.5
# Micro focus must be at least this to move small fish up.
MICRO_FOCUS_AT = 0.5

REASON_DEX_GAP = "New to you"
REASON_MICRO = "A small fish, like the ones you look for"


@dataclass(frozen=True)
class AnglerInterest:
    """What is known about one angler that bears on which fish are interesting."""

    caught: frozenset[str] = frozenset()  # match keys of every confirmed catch
    caught_species: int = 0
    explore: float | None = None  # the blended explore dial, only when the profile trusts it
    micro_focus: float | None = None  # likewise
    # Reserved for the signup questionnaire and goals model. Empty today; nothing reads it
    # until a signal that wants it is added to SIGNALS.
    goals: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Interest:
    score: float
    reason: str


@dataclass(frozen=True)
class Candidate:
    """A listed fish, as the signals see it."""

    scientific: str | None
    common: str | None


Signal = Callable[[Candidate, AnglerInterest], Interest | None]


def dex_gap(fish: Candidate, angler: AnglerInterest) -> Interest | None:
    """A fish not caught yet, once the angler has caught enough for a gap to mean something."""
    if angler.caught_species < MIN_SPECIES_FOR_HOOK:
        return None
    if is_caught(angler.caught, fish.scientific, fish.common):
        return None
    dial = 0.5 if angler.explore is None else angler.explore
    return Interest(score=_DIAL_FLOOR + dial, reason=REASON_DEX_GAP)


def micro_target(fish: Candidate, angler: AnglerInterest) -> Interest | None:
    """A small-bodied fish, for an angler whose logged trips lean towards them."""
    if angler.micro_focus is None or angler.micro_focus < MICRO_FOCUS_AT:
        return None
    name = (fish.common or "").lower()
    if not any(marker in name for marker in MICRO_MARKERS):
        return None
    return Interest(score=angler.micro_focus, reason=REASON_MICRO)


# Order is the tie-break for the reason shown when two signals score the same.
SIGNALS: tuple[Signal, ...] = (dex_gap, micro_target)


def interest_in(fish: Candidate, angler: AnglerInterest) -> Interest | None:
    """The sum of every signal's score, with the reason of the strongest one."""
    found = [i for sig in SIGNALS if (i := sig(fish, angler)) is not None]
    if not found:
        return None
    top = max(found, key=lambda i: i.score)  # max keeps the first of equals
    return Interest(score=sum(i.score for i in found), reason=top.reason)


def rank_for_angler(
    fish: list[T], angler: AnglerInterest | None, candidate_of: Callable[[T], Candidate]
) -> list[tuple[T, str | None]]:
    """The fish most interesting to this angler first, each with its reason or None.

    Stable: fish nobody has a reason to move keep the order they came in (the evidence
    order), and so do fish with equal interest. With no angler, nothing moves.
    """
    if angler is None:
        return [(f, None) for f in fish]
    scored = [(f, interest_in(candidate_of(f), angler)) for f in fish]
    scored.sort(key=lambda pair: -(pair[1].score if pair[1] is not None else 0.0))
    return [(f, i.reason if i is not None else None) for f, i in scored]


def angler_interest(db, user_id: int, jurisdiction: str = "CA-ON") -> AnglerInterest | None:
    """Read this angler's Dex and profile. None for no user; a failure reads as no signal."""
    if not user_id:
        return None
    try:
        from src.services.context import angler_profile
        from src.services.context.signals.algorithm import is_active

        caught = caught_keys(db, user_id, jurisdiction)
        profile = angler_profile(db, user_id=user_id)
        explore = profile.signals.get("explore")
        micro = profile.micro_focus
        return AnglerInterest(
            caught=caught,
            caught_species=caught_species_count(db, user_id),
            explore=explore.value if explore is not None and is_active(explore) else None,
            micro_focus=micro.value if micro.confidence > 0 else None,
        )
    except Exception:  # noqa: BLE001 - the personal layer must never break the answer
        logger.warning("angler interest unavailable", exc_info=True)
        return None
