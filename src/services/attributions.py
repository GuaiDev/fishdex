"""Who FishDex's data comes from, and on what terms.

One list, read by `GET /attributions` and by the test that stops a source from
being served without a credit. It has two halves:

  * the jurisdiction plugins' own sources, each with the `licence` and `url` its
    `SourceSpec` declares (Ontario's Open Government Licence and the others);
  * the global sources every area uses, which belong to no plugin.

Only sources that are actually in use appear: a plugin source that is still
`planned` serves nothing, so crediting it would be noise. The beta is Ontario
only (PLAN.md DL-1), so only the plugins named in `SERVED_JURISDICTIONS` are
listed; a jurisdiction is added there when its data is shipped, with licences
filled in first.
"""

from dataclasses import dataclass

from sqlite_utils import Database

from src.jurisdictions.registry import get_plugin

SERVED_JURISDICTIONS: tuple[str, ...] = ("CA-ON",)

_TILE_CREDIT = "https://www.openstreetmap.org/copyright"


@dataclass(frozen=True)
class Attribution:
    name: str
    licence: str
    url: str | None
    used_for: str
    credit: str | None = None
    """What the licence asks to be shown beside the data, when it asks for something."""

    def as_dict(self) -> dict[str, str | None]:
        return {
            "name": self.name,
            "licence": self.licence,
            "url": self.url,
            "used_for": self.used_for,
            "credit": self.credit,
        }


_GLOBAL: tuple[Attribution, ...] = (
    Attribution(
        name="iNaturalist",
        licence="Per observation: CC0, CC BY or CC BY-NC (set by each observer)",
        url="https://www.inaturalist.org",
        used_for="Species sightings on cards and in the coach",
        credit="Each sighting line names its observer and links to their profile.",
    ),
    Attribution(
        name="GBIF",
        licence="Per dataset: CC0, CC BY or CC BY-NC (set by each publisher)",
        url="https://www.gbif.org/terms",
        used_for="Museum, survey and citizen-science species records",
        credit="Records are cited with the name of the dataset they came from.",
    ),
    Attribution(
        name="OpenStreetMap",
        licence="Open Database Licence (ODbL) 1.0",
        url=_TILE_CREDIT,
        used_for="Map tiles, and the access and water features derived from OSM data",
        credit="© OpenStreetMap contributors",
    ),
    Attribution(
        name="Open-Meteo",
        licence="CC BY 4.0, free non-commercial tier",
        url="https://open-meteo.com/en/license",
        used_for="Weather and barometric pressure",
        credit="Weather data by Open-Meteo.com",
    ),
    Attribution(
        name="Water Survey of Canada",
        licence="Open Government Licence – Canada",
        url="https://wateroffice.ec.gc.ca/",
        used_for="River gauge levels and flows",
    ),
    Attribution(
        name="Wikimedia Commons",
        licence=(
            "Per file; the species illustrations are public-domain "
            "U.S. Fish and Wildlife Service works"
        ),
        url="/static/species-credits.html",
        used_for="Species illustrations",
        credit="Creator and source for each illustration are on the image credits page.",
    ),
)

_EBIRD = Attribution(
    name="eBird",
    licence="eBird Terms of Use (non-commercial)",
    url="https://www.birds.cornell.edu/home/ebird-api-terms-of-use/",
    used_for="Fish-eating bird sightings, as a weak sign of fish",
    credit="eBird, Cornell Lab of Ornithology",
)

_USED_FOR = {
    "hydro_network": "Stream and river lines",
    "water_quality": "Water chemistry readings (pH, dissolved oxygen, temperature)",
    "stocking": "Fish stocking history",
    "regulations": "Fishing regulations text",
    "species_ranges": "Native range of each species",
    "benthic": "Stream insect samples, a sign of water health",
    "geology": "Bottom type from surficial geology",
    "fish_observations": "Fish survey records",
    "salmon_escapement": "Salmon counts",
    "tidal": "Tide stations",
}

_OWN_WORK = "Compiled by FishDex; no third-party licence applies"


def _plugin_sources() -> list[Attribution]:
    out: list[Attribution] = []
    for code in SERVED_JURISDICTIONS:
        plugin = get_plugin(code)
        if plugin is None:
            continue
        for key, spec in plugin.sources.items():
            if spec.status != "implemented":
                continue
            label = f"{plugin.name}: {(spec.label or key).replace('_', ' ')}"
            used = _USED_FOR.get(key, key.replace("_", " "))
            licence = _OWN_WORK if spec.own_work else spec.licence or ""
            out.append(Attribution(label, licence, spec.url, used))
    return out


def _serves_ebird(db: Database | None) -> bool:
    if db is None or "bird_observations" not in db.table_names():
        return False
    return db["bird_observations"].count > 0


def attributions(db: Database | None = None) -> list[Attribution]:
    """Every source in use. eBird appears only when the database holds rows from it."""
    out = list(_GLOBAL)
    if _serves_ebird(db):
        out.append(_EBIRD)
    return out + _plugin_sources()


def attributions_payload(db: Database | None = None) -> dict:
    return {"sources": [a.as_dict() for a in attributions(db)]}
