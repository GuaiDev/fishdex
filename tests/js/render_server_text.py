"""Prints real context-layer render output as JSON for the chat markdown test."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.models.context import (  # noqa: E402
    ConditionsSlice,
    ContextField,
    EmptyReason,
    Provenance,
    ProvenanceKind,
    RecordsSlice,
    SpeciesRecord,
    StructureSlice,
    WaterSlice,
)
from src.services.context import render  # noqa: E402


def record(kind, source):
    return SpeciesRecord(
        species="Etheostoma blennioides",
        common_name="Greenside darter",
        count=2,
        provenance=Provenance(kind=kind, source=source),
    )


out = {
    "records": render.render_records(
        RecordsSlice(
            species=[
                record(ProvenanceKind.RECORD, "iNaturalist"),
                record(ProvenanceKind.WEB, "TRCA report"),
                record(ProvenanceKind.INFERENCE, "reasoning"),
            ],
            total_count=3,
            radius_km=5.0,
            escalated_to_web=True,
        )
    ),
    "empty_reasons": render.render_structure(
        StructureSlice(
            **{
                "stream_order": ContextField.empty(EmptyReason.FIELD_NOT_POPULATED_BY_SOURCE),
            }
        )
    )
    + "\n"
    + render.render_conditions(
        ConditionsSlice(water_temp_c=ContextField.empty(EmptyReason.LIVE_LOOKUP_FAILED))
    )
    + "\n"
    + render.render_water(WaterSlice(substrate=ContextField.recorded("gravel", source="MRD 128"))),
    "none_reasons": [f.explain() for f in (ContextField.empty(r) for r in EmptyReason)],
}
print(json.dumps(out))
