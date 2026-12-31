"""What one angler can actually do, read from their questionnaire answers.

Capabilities are stated facts about reach, not preferences about taste: how they get on
the water, how they travel, how far and how long they will go, and where they start. They
are declared, never inferred from trips, and they do not decay. A preference may change
what is *emphasised*; it can never widen a capability (see `services/context/feasibility`).

Every capability has a `state`, because "no" and "not said" are different facts with
different remedies:

  known      the person gave a limit or a set of options
  unbounded  they said there is no limit that matters (travel "as far as it takes", or a
             full day for time): nothing to enforce
  varies     they said it varies: a real answer, but no number to enforce
  unknown    they answered "Not sure yet"
  not_asked  no questionnaire answer exists (an account that predates the questionnaire,
             or a question added since): nothing is assumed

Only `known` ever limits anything. Every other state is reported as such and checked
against nothing, so an unanswered question can never silently pass as "fine".
"""

from typing import Literal

from pydantic import BaseModel, Field

from src.models.jurisdiction import JurisdictionCode

AccessMode = Literal["shore", "wading", "paddlecraft", "boat"]
Transport = Literal["walk", "cycle", "transit", "car", "mixed"]
CapState = Literal["known", "unbounded", "varies", "unknown", "not_asked"]


class WaterAccessCapability(BaseModel):
    """How the angler can fish most days. `occasional` is access they have only now and
    then (a borrowed or rented boat): it makes an outing possible, not an everyday one."""

    state: Literal["known", "unknown", "not_asked"] = "not_asked"
    routine: list[AccessMode] = Field(default_factory=list)
    occasional: list[AccessMode] = Field(default_factory=list)


class TransportCapability(BaseModel):
    state: Literal["known", "unknown", "not_asked"] = "not_asked"
    mode: Transport | None = None


class TravelCapability(BaseModel):
    """The longest one-way trip they said feels right, in minutes."""

    state: CapState = "not_asked"
    one_way_minutes: int | None = Field(default=None, gt=0)


class OutingTimeCapability(BaseModel):
    """The most time they normally have for one outing, travel included, in minutes."""

    state: CapState = "not_asked"
    total_minutes: int | None = Field(default=None, gt=0)


class HomeCapability(BaseModel):
    """Where they start from. A starting point, not a limit on where they may fish."""

    state: Literal["known", "unknown"] = "unknown"
    name: str | None = None
    lat: float | None = None
    lng: float | None = None
    jurisdiction: JurisdictionCode | None = None


class CapabilityProfile(BaseModel):
    """The typed capability profile: the newest questionnaire answers, one field per
    capability, each saying whether it is known."""

    answer_version: str | None = None
    """The questionnaire answer version these were read from; None when there is none."""
    water_access: WaterAccessCapability = Field(default_factory=WaterAccessCapability)
    transport: TransportCapability = Field(default_factory=TransportCapability)
    travel_limit: TravelCapability = Field(default_factory=TravelCapability)
    outing_time: OutingTimeCapability = Field(default_factory=OutingTimeCapability)
    home: HomeCapability = Field(default_factory=HomeCapability)

    @property
    def answered(self) -> bool:
        """Whether any questionnaire answer exists. False for an account that predates it."""
        return self.answer_version is not None

    @property
    def anything_known(self) -> bool:
        """Whether at least one capability can limit something."""
        return any(
            s == "known"
            for s in (
                self.water_access.state,
                self.transport.state,
                self.travel_limit.state,
                self.outing_time.state,
            )
        )


# ── feasibility of one place for one angler ───────────────────────────────────

AccessVerdict = Literal["fits", "occasional", "not_available", "unknown"]
ReachVerdict = Literal["beyond", "unverified", "unbounded", "unknown"]


class AccessCheck(BaseModel):
    """Whether the angler's way of fishing matches how the place is fished.

    `fits`: a way the place can be fished is one they have every day. `occasional`:
    only by access they have now and then. `not_available`: the map says the place is
    reached only in a way they do not have. `unknown`: not enough is mapped, or they have
    not said; shown as unknown, never passed as fine.
    """

    verdict: AccessVerdict
    basis: str | None = None
    """A short code for why: 'mapped_launch_only', 'mapped_fishing_spot', 'launch_mapped',
    'angler_unknown', 'access_not_mapped' ..."""
    needs: list[AccessMode] = Field(default_factory=list)
    """The ways in the place can be fished from, as far as it is known."""
    detail: dict = Field(default_factory=dict)


class ReachCheck(BaseModel):
    """One travel or time bound applied to one place.

    The distance is straight-line from the starting area and travel time is never
    routed, so the bound is only ever *enforced* where the place is out of reach even at
    the fastest plausible speed (`beyond`). Otherwise it is `unverified`: not shown to be
    in reach, and said so.
    """

    verdict: ReachVerdict
    km: float | None = None
    bound_minutes: int | None = None
    minimum_minutes: int | None = None
    """The least the trip could take (one way for travel; there and back plus a short
    time on the water for outing time), at the fastest plausible speed for their transport."""
    basis: str | None = None


class SpotFeasibility(BaseModel):
    """Everything the capability profile says about one place for one angler."""

    access: AccessCheck
    travel: ReachCheck
    time: ReachCheck

    @property
    def excluded(self) -> bool:
        """A hard mismatch: the place is not something to suggest to this angler."""
        return (
            self.access.verdict == "not_available"
            or self.travel.verdict == "beyond"
            or self.time.verdict == "beyond"
        )
