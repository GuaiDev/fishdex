"""The read side of "what fish can be here": classify, grade, personalise, render.

`GET /map/species-at` returns this. The shared part (which fish, in which group) is
the same for every angler and costs no model call; the per-user part is only the
order and the short reason on a fish (`species_interest`), computed for the request
and never stored. The feature is off unless `FISHDEX_SPECIES_AT` is set.
"""

from sqlite_utils.db import Database

from src.models.species_at import SpeciesAtResponse
from src.services.context.assemblage import species_at
from src.services.context.render import render_species_at
from src.services.coverage.notice import coverage_notice
from src.services.species_interest import Candidate, angler_interest, rank_for_angler


def build_species_at(
    db: Database, lat: float, lng: float, user_id: int | None = None
) -> SpeciesAtResponse:
    a = species_at(db, lat, lng)
    angler = angler_interest(db, user_id, a.jurisdiction) if user_id else None

    def candidate(g) -> Candidate:
        return Candidate(g.scientific, g.common)

    return render_species_at(
        a,
        rank_for_angler(a.here, angler, candidate),
        rank_for_angler(a.possibly, angler, candidate),
        lat=lat,
        lng=lng,
        stocking_loaded=_stocking_loaded(db),
        coverage_notice=coverage_notice(db, lat, lng),
    )


def _stocking_loaded(db: Database) -> bool:
    return "stocking_records" in db.table_names() and db["stocking_records"].count > 0
