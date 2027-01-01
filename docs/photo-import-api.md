# Photo import API

Optional, after signup: an angler starts their collection from past fishing photos they
choose themselves. A web app cannot browse a camera roll, and nothing here scans one.
The suggestions are only suggestions: nothing becomes a catch until the angler says it was
theirs and commits. All routes need a bearer token and are owner-scoped (another angler's
batch is a 404).

| Route | What it does |
|---|---|
| `POST /photo-import/batches` | Body `{"agreed": true, "use_ai": bool, "use_location": bool}`. `agreed` records that the disclosure was shown (photos go to this server and, with `use_ai`, to the AI service). `use_location` defaults to false; without it GPS is never read. Returns `{batch_id, max_photos}`. |
| `POST /photo-import/batches/{id}/photos` | Multipart, one `photo`. At most 20 per batch (the six-photo trip limit is untouched). Reads capture date (and GPS, if opted in) from the **original** bytes, then stores a resized JPEG with no EXIF. Exact duplicates (sha256 of the original) come back as `state: "duplicate"` with no stored copy and no model call. If the daily budget is refused the photo still imports for manual review. |
| `GET /photo-import/batches/{id}` | Items, plus `species_options` (the region's pool) for the manual picker. |
| `POST /photo-import/batches/{id}/commit` | `{"decisions": [{item_id, mine, species?, date?, keep_location?}]}`. Only `mine: true` photos become catches; the rest, and unanswered ones, are deleted. `species` null keeps it unidentified (stored unconfirmed, never fills a Dex silhouette). `date` is `YYYY-MM-DD`, `YYYY-MM`, `YYYY`, or null (unknown). Any invalid decision is a 422 and saves nothing. |
| `POST /photo-import/batches/{id}/cancel` | Makes no catches and removes every stored copy. |

## What a commit writes

One session with `origin = 'photo_import'`, one stop per catch (no place, gear, technique or
outcome), one catch per photo with `capture_date`/`date_precision` and `import_item_id`. No
count, length or bait is ever guessed. Coordinates go on the catch only when the angler
opted in and ticked keep-location; they are never placed on a stop or the map.

Imported sessions are historical evidence: session and stop counts that describe how the
angler fishes now (derived user layer, pattern detection, `sessions_since`, `GET /sessions`)
exclude them through `storage/angler_profile.py::current_sessions_clause`. In
`GET /fishdex` an imported-only species has `isNewFind: false` and
`firstPhotographedInImport: true`; copy must say "first photographed in your imported
records", never "first-ever catch".

## Follow-ups (not decided here)

- **Quota:** each AI-suggested photo spends `PHOTO_COST` units of the daily budget, so one full
  batch of 20 is 40 units against the default limit. A separate import allowance needs
  measured image sizes, provider tokens and cost first; no number is set.
- **Retention:** copies of photos the angler keeps are stored like any catch photo. The client
  cancels the batch when the dialog closes and, best effort, on page hide. A batch abandoned in a
  way the browser cannot report (crash, lost connection) stays until the operator removes it;
  there is no server-side expiry, and provider retention is not documented.
- Undo of a committed batch; region choice for out-of-area history (the pool is the angler's
  home jurisdiction); grouping photos into real trips; an on-device fish detector; HEIC EXIF
  is read through Pillow but has no fixture.
