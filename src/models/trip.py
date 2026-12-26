"""A fishing trip — completed or planned for the future."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.models.catch import Catch
from src.models.context import ContextField
from src.models.jurisdiction import JurisdictionCode


class Trip(BaseModel):
    id: int | None = None
    status: Literal["planned", "completed"] = "completed"
    date: date
    planned_for: date | None = None
    jurisdiction: JurisdictionCode
    location_name: str
    lat: float | None = None
    lng: float | None = None
    species_caught: list[Catch] = Field(default_factory=list)
    conditions: dict[str, Any] = Field(default_factory=dict)
    gear_used: list[str] = Field(default_factory=list)
    notes: str = ""
    what_worked: str = ""
    what_didnt: str = ""
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)


class OutingStop(BaseModel):
    """One stop of the outing being reflected on, as logged."""

    name: str | None = None
    lat: float | None = None
    lng: float | None = None
    was_productive: bool = False
    species_caught: list[str] = Field(default_factory=list)
    technique: str | None = None

    @property
    def is_blank(self) -> bool:
        """A blank is a stop that logged no fish, whatever its was_productive flag says."""
        return not self.species_caught and not self.was_productive


class OutingFacts(BaseModel):
    """What was logged about one outing, with how each condition is known.

    `conditions` holds one ContextField per snapshot value, in the order they
    are shown. A value the snapshot did not capture is an empty field with its
    reason, never a missing key: a blank in the conditions is information.
    """

    session_id: int
    date: str | None = None
    season: str | None = None
    time_of_day: str | None = None
    stops: list[OutingStop] = Field(default_factory=list)
    conditions: dict[str, ContextField] = Field(default_factory=dict)

    @property
    def is_blank(self) -> bool:
        return bool(self.stops) and all(s.is_blank for s in self.stops)
