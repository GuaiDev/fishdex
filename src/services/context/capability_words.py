"""The words for the capability profile and for the checks run against it.

Wording only, no logic about who may do what (that is `feasibility.py`). Used by
`render.py`, which is the one place context becomes text; the spot list and spot card
reach these strings through it.
"""

from src.models.capabilities import (
    AccessCheck,
    AccessMode,
    CapabilityProfile,
    ReachCheck,
)

HEADER = "## What this angler can do (their own answers: declared, not observed)"

RULES = (
    "These are limits, not tastes. Suggest only what fits them. Their style and goals "
    "decide what to emphasise among things that fit; they never make something outside "
    "these limits acceptable, however well it would suit their style.",
    "Never suggest an outing that needs a way of fishing they do not have (a boat for "
    "someone who fishes from the shore). Access they have only now and then may be "
    "mentioned as an occasional option, never as the everyday plan.",
    "A line that says 'not stated' or 'not sure' is unknown, not fine and not tight: do "
    "not assume either. Say what you would need to know.",
    "Distances are straight-line from their starting area and travel time is not "
    "checked: do not tell them a place is within their limit, only that it is not shown "
    "to be outside it.",
)

NOT_ASKED = (
    "They have not answered the questions about how they fish, travel and how long "
    "they have, so none of this is known. Do not assume a boat, a car or a free day."
)

FIT_TITLE = "Fits what you can do"
FIT_NOTE = (
    "Based on your own answers, only you see this. Distances are straight-line and travel "
    "time is not checked; anything not mapped or not stated is shown as unknown."
)

_MODE_WORDS: dict[str, str] = {
    "shore": "from the shore, the bank or a pier",
    "wading": "wading, when conditions allow (conditions are not checked here)",
    "paddlecraft": "a kayak, canoe or other paddlecraft",
    "boat": "a powered boat",
}
_OCCASIONAL_WORDS: dict[str, str] = {"boat": "a borrowed or rented boat, now and then"}

_TRANSPORT_WORDS = {
    "walk": "on foot",
    "cycle": "by bike",
    "transit": "by public transport",
    "car": "by car or a ride",
    "mixed": "a mix of ways",
}

_NEEDS_WORDS: dict[str, str] = {
    "shore": "the shore",
    "wading": "wading",
    "paddlecraft": "a paddlecraft",
    "boat": "a boat",
}


def duration(minutes: int) -> str:
    if minutes % 60 == 0:
        hours = minutes // 60
        return "1 hour" if hours == 1 else f"{hours} hours"
    return f"{minutes} minutes"


def capability_lines(cap: CapabilityProfile) -> list[str]:
    """One line per capability, each saying plainly when it is not known."""
    w = cap.water_access
    if w.state == "known":
        ways = [_MODE_WORDS[m] for m in w.routine]
        later = [_OCCASIONAL_WORDS[m] if m in _OCCASIONAL_WORDS else str(m) for m in w.occasional]
        parts = []
        if ways:
            parts.append("every day: " + "; ".join(ways))
        if later:
            parts.append("only occasionally: " + "; ".join(later))
        access = " | ".join(parts)
    else:
        access = "not sure yet" if w.state == "unknown" else "not stated"
    t = cap.transport
    transport = (
        _TRANSPORT_WORDS[t.mode]
        if t.state == "known" and t.mode
        else ("not sure yet" if t.state == "unknown" else "not stated")
    )
    travel = cap.travel_limit
    outing = cap.outing_time
    return [
        f"- How they fish: {access}",
        f"- How they get there: {transport}",
        f"- Travel each way: "
        f"{_bound(travel.state, travel.one_way_minutes, 'no limit that matters')}",
        f"- Time for an outing, travel included: "
        f"{_bound(outing.state, outing.total_minutes, 'a full day')}",
        _home_line(cap),
    ]


def _bound(state: str, minutes: int | None, unbounded: str) -> str:
    if state == "known" and minutes:
        return f"up to {duration(minutes)}"
    return {
        "unbounded": unbounded,
        "varies": "it varies (no limit to apply)",
        "unknown": "not sure yet",
    }.get(state, "not stated")


def _home_line(cap: CapabilityProfile) -> str:
    h = cap.home
    if h.state != "known":
        return "- Starting area: not set"
    where = f" ({h.jurisdiction})" if h.jurisdiction else ""
    return f"- Starting area: {h.name or 'a saved point'}{where} (a starting point, not a limit)"


# ── one place ─────────────────────────────────────────────────────────────────


def access_text(check: AccessCheck) -> str:
    v, b = check.verdict, check.basis
    if v == "fits" and b == "mapped_fishing_spot":
        return "A mapped public fishing spot, which suits fishing from the shore."
    if v == "fits":
        return "Reached by water: the map shows a boat launch here, which suits how you fish."
    if v == "occasional":
        return (
            "Only with a borrowed or rented boat, which you have now and then rather than "
            "every day."
        )
    if v == "not_available":
        return (
            "The only way in the map shows is a boat launch, and you do not fish from a boat "
            "or paddlecraft. The map may be missing a path to the bank."
        )
    if b == "angler_unknown":
        return "You have not said how you fish, so this is not checked."
    if b == "launch_mapped":
        return (
            "A boat launch is mapped nearby. Whether the bank can be fished from here is "
            "not mapped."
        )
    if b == "mapped_fishing_spot":
        return "A mapped fishing spot for the bank. It is not checked against how you fish."
    return "How this water is fished (bank, wading or boat) is not mapped, so it is not checked."


def travel_text(check: ReachCheck) -> str:
    km = check.km
    if check.verdict == "beyond":
        return (
            f"About {km:g} km from your starting area in a straight line, more than your "
            f"{duration(check.bound_minutes or 0)} each way even at top speed."
        )
    if check.verdict == "unverified":
        return (
            f"About {km:g} km from your starting area in a straight line. The travel time "
            f"is not checked against your {duration(check.bound_minutes or 0)} each way."
        )
    if check.verdict == "unbounded":
        away = f"About {km:g} km from your starting area. " if km is not None else ""
        return away + "You said distance is no limit."
    if check.basis == "no_starting_area":
        return "No starting area is set, so distance is not checked."
    return "You have not given a travel limit, so distance is not checked."


def time_text(check: ReachCheck) -> str:
    if check.verdict == "beyond":
        return (
            f"Too far for the time you have: there and back is at least "
            f"{duration(check.minimum_minutes or 0)} with a short time on the water, and "
            f"you usually have {duration(check.bound_minutes or 0)}."
        )
    if check.verdict == "unverified":
        return (
            f"Your outings are {duration(check.bound_minutes or 0)}, travel included. The "
            f"travel time is not checked, so whether this leaves time on the water is not known."
        )
    if check.verdict == "unbounded":
        return "You said you have a full day, so time is no limit."
    if check.basis == "varies":
        return "You said your time varies, so it is not checked."
    if check.basis == "no_starting_area":
        return "No starting area is set, so the time needed is not checked."
    return "You have not said how much time you have, so it is not checked."


def needs_words(modes: list[AccessMode]) -> str:
    return " or ".join(_NEEDS_WORDS[m] for m in modes)
