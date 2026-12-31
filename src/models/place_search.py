"""One result of searching for a place by name, for the starting-area question."""

from pydantic import BaseModel, Field


class PlaceHit(BaseModel):
    """A named place a person can pick as where they start a fishing trip.

    Region-generic: the label says which region it is in (as the source names it) so a
    person can tell two towns of the same name apart. No jurisdiction code is returned or
    typed by anyone; the questionnaire reads it from the chosen point.
    """

    name: str = Field(min_length=1)
    """The short name, such as "Oakville"."""
    label: str = Field(min_length=1)
    """The full line the person confirms, such as "Oakville, Halton Region, Ontario, Canada"."""
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    kind: str | None = None
    """What the source calls it (town, lake, river, park ...), for display only."""
