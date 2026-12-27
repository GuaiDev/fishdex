"""Which kinds of water a fish can be in: the hidden safety check behind "what fish can be here".

`data/registry/species_water_traits.csv` lists, per species, the water classes it can
plausibly be recorded in. It is used one way only: to rule a fish *out* of a tapped
water it clearly does not fit (a headwater-creek dace at a harbour, a lake trout in a
creek). Passing the check never puts a fish on a card; only a record does.

Every row is marked `basis`. The shipped rows are all `inference`: written from the
species file's own habitat notes and general ecology, not transcribed from Coker,
Portt & Minns (2001) or any other cited source, and not checked against one. They are
deliberately generous (only clear mismatches are excluded) because a wrongly excluded
fish just goes unlisted, which is the safe way to be wrong here.

A species with no row is not ruled out of anything. A tapped `stream` (a mapped stream
whose size the data does not give) fits a species that fits a creek or a river.
"""

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TRAITS_PATH = Path("data/registry/species_water_traits.csv")
ANY_WATER = "*"
_UNSIZED = "stream"
_SIZED = ("creek", "river")


@dataclass(frozen=True)
class WaterTrait:
    scientific_name: str
    common_name: str
    water_classes: frozenset[str]  # empty means any water
    basis: str  # "inference" or "record"
    source: str

    def fits(self, water_class: str) -> bool:
        if not self.water_classes:
            return True
        if water_class == _UNSIZED:
            return bool(self.water_classes & {_UNSIZED, *_SIZED})
        return water_class in self.water_classes


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, WaterTrait]:
    out: dict[str, WaterTrait] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            raw = (row["water_classes"] or "").strip()
            trait = WaterTrait(
                scientific_name=row["scientific_name"].strip(),
                common_name=row["common_name"].strip(),
                water_classes=frozenset() if raw == ANY_WATER else frozenset(raw.split("|")),
                basis=row["basis"].strip(),
                source=row["source"].strip(),
            )
            out[trait.common_name.lower()] = trait
            out[trait.scientific_name.lower()] = trait
    return out


def trait_for(
    scientific: str | None, common: str | None, path: Path = TRAITS_PATH
) -> WaterTrait | None:
    """The trait row for a species by common name, else scientific name; None when unlisted."""
    if not path.exists():
        return None
    table = _load(str(path))
    for key in (common, scientific):
        if key and key.strip().lower() in table:
            return table[key.strip().lower()]
    return None


def ruled_out_of(scientific: str | None, common: str | None, water_class: str) -> bool:
    """True when the species clearly does not fit this class of water. Unknown species are
    never ruled out. Hatchery hybrids (splake, tiger muskie) are listed for inland lakes only,
    which is where they are stocked, so a record of one anywhere else is ruled out."""
    trait = trait_for(scientific, common)
    return trait is not None and not trait.fits(water_class)
