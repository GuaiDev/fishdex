# Conservation-status snapshots

Run from the repository root against the **local seed**, before uploading it:

```sh
uv run python -m src.cli.main migrate
uv run python -m src.cli.main load-species-ranges
uv run python -m src.cli.main verify-species-status --file data/registry/cosewic_2024.csv
uv run python -m src.cli.main verify-species-status --file data/registry/ontario_saro_2026.csv
```

`DATA_DIR` selects the directory containing `fishing.db` (default `data/`).
Loading the range JSON resets its status provenance, so always run both
verification commands after loading. Do not load test observations into the
seed. Upload and import it using [the deployment procedure](../../deploy/README.md).
The ignored database is an operator artifact; these commands and the acceptance
test reproduce its species table from committed inputs.

## Ontario SARO extract

`ontario_saro_2026.csv` contains the 36 fish rows with a supported listed
`SARO_STATUS` from the Ontario Natural Heritage Information Centre (NHIC)
[Ontario Species List workbook](https://www.publicdocs.mnr.gov.on.ca/srb/Ontario_Species_list.xlsx),
linked by Ontario's [Get natural heritage information](https://www.ontario.ca/page/get-natural-heritage-information)
page. The workbook's Introduction says it was created June 18, 2026; downloaded
December 27, 2026. This is a dated SARO snapshot, not a claim about current legal
protection. Consult the current Ontario regulation for legal requirements.

Workbook SHA-256:
`e5419f941b35e248868804befd68a5f6cba64b3529afe56f5525988b881324f2`.

Extraction uses the `Fishes` sheet, preserving `ENGLISH_COMMON_NAME` and
`SCIENTIFIC_NAME` exactly. Map `END` to `Endangered`, `THR` to `Threatened`,
`SC` to `Special Concern`, and `EXP` to `Extirpated`. Exclude blank statuses,
`NAR` (not at risk), `DD` (data deficient), and `EXT` (extinct, not represented by
the application's status vocabulary). No assessment date is inferred from the
workbook creation date or its record modification dates. Every output row
carries the workbook citation and URL. Federal columns are not imported.

To reproduce the extract after downloading that workbook:

```python
import csv
import openpyxl

book = openpyxl.load_workbook("Ontario_Species_list.xlsx", read_only=True, data_only=True)
values = iter(book["Fishes"].values)
header = next(values)
statuses = {"END": "Endangered", "THR": "Threatened", "SC": "Special Concern", "EXP": "Extirpated"}
with open("ontario_saro_2026.csv", "w", newline="") as output:
    writer = csv.writer(output)
    writer.writerow(["species", "scientific_name", "ontario_status", "source", "source_url"])
    for values_row in values:
        row = dict(zip(header, values_row))
        if row["SARO_STATUS"] in statuses:
            writer.writerow([
                row["ENGLISH_COMMON_NAME"], row["SCIENTIFIC_NAME"], statuses[row["SARO_STATUS"]],
                "Ontario NHIC Ontario Species List, SARO_STATUS, June 18 2026",
                "https://www.publicdocs.mnr.gov.on.ca/srb/Ontario_Species_list.xlsx",
            ])
```

The 69-row seed has **12 verified and 57 unverified** after both exports.
COSEWIC matches 12; SARO matches five of those same species (American Eel,
Paddlefish, Pugnose Shiner, Redside Dace, Spotted Gar). For those five, the later
SARO run replaces the COSEWIC citation and clears federal fields, as the existing
verifier requires when a source does not supply an authority's status. All five
remain listed. SARO adds no new exact species matches. Population-qualified
listings (including Lake Sturgeon and Eastern Sand Darter) are retained verbatim
and cannot verify the broader seed rows. An absent listing is never converted
to "Not at Risk". Exceeding 12 verified requires a cited assessment matching an
additional seed species or a separate design for population-scoped status.

`tests/test_seed_species_status.py` exercises both the COSEWIC-only and combined
seed: 69 rows, status coverage present, all 57 unverified rows still fail closed,
and a spot beside Redside Dace and Creek Chub withholds the former and names the
latter. Tests use temporary databases only.
