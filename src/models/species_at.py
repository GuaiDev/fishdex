"""The "what fish can be here" answer for one tapped point on water.

Two groups, always in this order and always both present: "Here" (solid record
evidence on the same connected water) and "Possibly here". There is no third
group and no "not here" tag: a fish the rules rule out is simply never listed.

Everything a person reads is already written (by `render_species_at()` in
services/context/render.py and nowhere else), so the client joins nothing. A fish
is listed only because a precise, dated record of it exists on this water; the
record that put it there travels with it as `cite`. No percentages, no scores, no
catch promise.
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

# What kind of water the tapped point is. `stream` is a mapped stream whose size
# the data does not say (neither a named creek nor a named river).
WaterClass = Literal[
    "creek", "river", "stream", "river_mouth", "great_lake_nearshore", "inland_lake"
]
GroupKey = Literal["here", "possibly_here"]
# Why there is no answer at all, each with a different remedy for the reader.
#   not_on_water         no mapped water near the tap: move the pin
#   first_nations_water  we do not suggest or predict inside these waters
#   status_unavailable   no species status file for this jurisdiction: no fish are named
EmptyKey = Literal["not_on_water", "first_nations_water", "status_unavailable"]


class SpeciesAtFish(BaseModel):
    """One fish listed in a group, with the record that put it there."""

    name: str  # common name when we have one
    scientific_name: str | None = None
    cite: str  # "Royal Ontario Museum survey (fyke net), 2016", ready to show in brackets
    evidence: Literal["survey", "sighting"]
    date: str | None = None
    observer: str | None = None
    observer_url: str | None = None
    # Set only by the personal layer: why this fish was moved up for this angler.
    highlight: str | None = None


class SpeciesAtGroup(BaseModel):
    key: GroupKey
    title: str
    species: list[SpeciesAtFish] = Field(default_factory=list)


class SpeciesAtPlace(BaseModel):
    """What the tapped point was taken to be."""

    lat: float
    lng: float
    water_class: WaterClass | None = None
    label: str | None = None  # "River mouth", "Creek", "Lake shore"
    water_name: str | None = None  # "Credit River", only where a source names it
    note: str | None = None  # how it was classified, when that was a stretch


class SpeciesAtResponse(BaseModel):
    place: SpeciesAtPlace
    title: str
    scope_line: str  # about which fish live in this water, not how the fishing will go
    groups: list[SpeciesAtGroup]
    empty_key: EmptyKey | None = None
    empty_text: str | None = None
    notes: list[str] = Field(default_factory=list)
    coverage_notice: str | None = None
    personalised: bool = False  # True when the angler's own history ordered or marked the fish

    @model_validator(mode="after")
    def _two_groups_in_order(self):
        if [g.key for g in self.groups] != ["here", "possibly_here"]:
            raise ValueError("a species-at answer has exactly the groups here, possibly_here")
        listed = {s.name.lower() for g in self.groups for s in g.species}
        if len(listed) != sum(len(g.species) for g in self.groups):
            raise ValueError("a fish is listed in one group only, once")
        return self
