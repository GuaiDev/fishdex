# Angler profile API

How FishDex personalises its presentation as someone logs trips, for whoever builds the
map, dex, log form and pin UI. **Groundwork:** every weight, threshold and prominence is a
named constant (in `src/services/context/profile.py` and `src/services/presentation.py`) and
none of them is final.

You can build against it without a running server: **`tests/fixtures/profile_api_responses.json`**
holds real responses for user 1, recorded after replaying their logged trips into a dev copy
of the database with GBIF and iNaturalist species counts. (`richness_basis` is emptied there
so no pulled data is committed.)

## The one rule

**A profile never filters facts.** It changes what is emphasised and how things are worded,
nothing else. Every element is always available. The backend returns structured facts plus
`term_id`s and per-element prominence values; the component decides how loudly to render.
There are no modes, no "you've shifted" moments and no beginner/expert level anywhere.

## What the profile is

Two independent signals, both recomputed once per logged session (the same recompute that
rebuilds the derived user layer):

- **Orientation**: one continuous value, `0` = specialist, `1` = lifelister, plus a
  `confidence`. It moves slowly: a decay-weighted average with a neutral prior, so a few
  trips barely move it. It is not a species count. Catches are compared against what was
  recorded at that place (`local_richness`), and intent counts over outcome: a new species
  recorded at the water you travelled to counts fully, one nothing recorded there counts
  little, and returning to the same water for the same species (on a later session, not
  another stop in the same one), or the same species in another season, counts toward
  specialist. Only confirmed catches are read.
- **Size focus** and **micro focus**: two separate soft values (the decayed share of catches
  with a size recorded, and of small-bodied species). They are not part of the spectrum.
- **Literacy per concept**: one state per `term_id` (`unseen`, `introduced`, `familiar`) with
  the evidence behind it: logged near one, saved a pin near one, opened its definition, seen
  it on the map.

Every value is stored as **value + source (`inferred` | `declared`) + weight**. A declared
value is either a starting value that fades as trips are logged (its weight halves every 10
sessions) or a settings override that holds until cleared.

## Routes

All need `Authorization: Bearer <token>`. Every route reads the user from the token, never
from the path or the body.

### `GET /profile`

The full profile: `orientation`, `size_focus`, `micro_focus` (each `{value, confidence,
inferred, declared}`), `concepts` (per term: `state`, `source`, `evidence[]`) and
`session_evidence[]` (what each logged session contributed to the orientation, with reasons).
`signals` (added later, absent from older recordings) holds one reading per registered signal:
`water_type` (`shares` by water type: river, creek, lake, pond, great_lake; where trips and pins
have been, never what was caught) and `explore` (a 0..1 dial, 1 = explorer, 0 = regular, with
`inferred`/`declared` like the values above). Each carries `confidence`, a plain-sentence
`summary` ("you mostly fish creeks") and `evidence[]`; `unresolved` counts stops that were on no
mapped water and so were left out. Older trips and pins count for less (half-life 20 sessions).
For settings and for checking what has been inferred. Not needed to render the map or the dex.

### `GET /profile/presentation`

What the UI reads. Every number is a prominence from `0.15` (quiet, still reachable by
tapping in) to `1.0`.

| section | keys |
|---|---|
| `basis` | the profile values it was computed from, including `effective_lean` (orientation pulled toward 0.5 by low confidence) |
| `map.labels.<term_id>` | `state`, `label_mode` (`plain`: plain-language wording; `term_with_definition`: the term, tap for meaning; `term`: the term alone), `prominence` |
| `map.default_layer_density` | the share of layers drawn by default. It grows as concepts become familiar |
| `map.more_detail_toggle` | always `true`: nothing is locked out |
| `map.water_body_mix` | the lake/pond/river balance for the water-body-first view. Fixed, never personalised |
| `dex.*` | lifelist side: `family_completion`, `recorded_near_not_caught`, `lifer_markers`. Specialist side: `seasonal_timeline`, `catches_by_conditions`, `species_depth`. Middle: `journal_timeline`. Side values: `size_records`, `small_species`. One layout; elements fade |
| `log_form.defaults` | `species`, `place`, `photo`, `trip_rating`: always `1.0` |
| `log_form.details.<field>` | `prominence`, `start_expanded`, `available` (always `true`) |
| `log_form.species_order_weights` | how much to weight `your_targets`, `recorded_here_not_caught` and `recently_logged` when ordering the species picker |
| `pins.*` | `target_species_context` and `conditions_context` (specialist side), `uncaught_recorded_cue` (lifelist side) |

The wording itself comes from **`GET /terms`**: per `term_id`, `plain`, `technical`,
`definition` and `mapped_from` (where features of that type come from on the map, or `null`
when there is no map layer for it yet). A `plain` label shows `plain`; a `term` label shows
`technical`.

### `POST /profile/concept-events`

`{"term_id": "confluence", "kind": "definition_opened" | "seen_on_map", "ref": "<optional id>"}`
→ `201 {"id": …}`. Send it when someone opens a definition or a feature is drawn for them.
It is folded in at the next logged session, so wording never changes mid-visit. An unknown
term or kind gets `400`.

### `PUT /profile/declared/{key}` and `DELETE /profile/declared/{key}`

`{"value": 0..1, "weight": 0..50 (default 3), "override": false}`. Keys: `orientation`,
`size_focus`, `micro_focus`, `signal:explore` (the explore dial: `0` goes back to the same water,
`1` always tries new water) and `concept:<term_id>` (value `0` unseen, `0.5` introduced,
`1` familiar). The other signals cannot be declared (`400`). Any other key, including any skill or expertise field, gets `400`. So does a
non-finite weight or one above `MAX_DECLARED_WEIGHT` (`src/storage/angler_profile.py`).

- The signup questionnaire writes `override: false` starting values that fade (see
  `GET`/`PUT /profile/questionnaire` below; the pair answers seed `orientation`,
  `signal:explore`, `size_focus` and `micro_focus`).
- A settings override writes `override: true`. It holds exactly and applies on the next read.
  `DELETE` hands the value back to behaviour (`404` if there was nothing to clear).

### `GET /profile/questionnaire` and `PUT /profile/questionnaire`

The signup questions (`GET /onboarding/questions`, public) are answered again from settings.
`GET` returns `{questions_version, version, questions, answers, unanswered}`: `answers` holds
only the answers that still fit the current questions and `unanswered` names the rest (every
question, for an account that predates the questionnaire).

`PUT {"answers": {<question id>: <answer>, ...}}` takes **all** of them, validated exactly like
signup (`422` with `detail.problems` naming each bad question; nothing is saved). "Not sure" is a
valid answer to every question. It stores the set as a new answer version (`<version>.r<n>`; the
earlier ones are kept), replaces the home, and updates the declared values in one transaction.
The result is `{version, home, declared: {<key>: {status, value, weight}}}` where `status` is:

- `set`: written as a fading starting value (`override: false`);
- `unchanged`: same value and weight as before, not rewritten, so the fade is not restarted;
- `cleared`: the answer is now Not sure (or Both on a pair where Both seeds nothing), so the
  seed an earlier answer wrote was removed;
- `kept_override`: the person set this value from the Account sliders, which an answer never
  overwrites; clear it with `DELETE /profile/declared/{key}` to let the answer apply;
- `none`: nothing to write and nothing was there.

`PUT` (and signup) also take an optional `"presented_order": {<pair id>: ["a", "b"] | ["b", "a"]}`:
the left-to-right order each this-or-that pair was shown in, which is random per session. It is
stored on that pair's answer row (`questionnaire_answers.presented_order`) so a lean toward the left
card can be audited later; it never changes what an answer means. Only pairs the screen showed are
sent. A malformed order is a `422` (key `presented_order.<pair id>`) and nothing is saved. When a
save does not show a pair again and its answer is unchanged, the order it was first answered under
is carried to the new version; a changed answer with no order shown has none (`NULL`, never guessed).

### What the capability answers do

`water_access`, `transport`, `travel_limit`, `outing_time` and the starting area are read as a
typed **capability profile** (`context.capabilities(db, user_id=...)`, `CapabilityProfile` in
`src/models/capabilities.py`) from the newest answer version, on every request, with no cache.
Each field has a `state`: `known`, `unbounded` (travel "as far as it takes", time "a full day"),
`varies`, `unknown` (answered "Not sure yet") or `not_asked` (no answer exists). Only `known`
limits anything; the rest are reported as what they are and checked against nothing, so a missing
answer never passes as "fine". Capabilities are declared, never inferred from trips, and never decay.

They are limits, not tastes: they are applied after ranking and before any style, so a preference
(the explore dial, water type, a pair answer) can reorder what fits and can never bring back what
does not.

- **Coach and chat** prompts carry a "What this angler can do" block, ahead of the style block,
  with the rule that style never widens it (`render_capabilities`).
- **`GET /map/spots?new_to_me=true`** leaves out spots the angler cannot do, and says so in
  `meta.capabilities` = `{left_out, examples: [{spot_id, title, reasons[]}]}`. Each spot kept
  carries `properties.fits_you` = `{title, excluded, items: [{kind: access|travel|time, verdict, text}], note}`.
  Only an angler who answered the capability questions is filtered or annotated.
- **`GET /map/spots/{spot_id}`** has `card.fit_for_you` (same shape, `null` when they have not
  answered). It is per person and never part of the shared card.
- **`explore_water`** (the agent tool; `explore()`) leaves out reaches beyond their travel or time,
  counts them in `excluded_by_capability`, and gives each result a `feasibility`.

What is enforced, and what is not. **Distance** is straight-line from the starting area and
travel time is never routed, so a bound is enforced only where the place is out of reach even at
the fastest plausible speed for how they travel (on foot 6, bike 25, public transport 60, car and
"a mix" or unstated 100 km/h): verdict `beyond`. Anything else is `unverified`, shown as "not
checked against your limit", never as a fit. Outing time counts there and back plus 30 minutes on
the water. **Access** comes from what the spot record holds: a mapped public fishing spot suits the
shore; a boat launch with no parking, trailhead or road crossing mapped nearby is "reached only by
water, as mapped" and is left out for someone with no boat or paddlecraft (a borrowed boat reads
"occasional"). The data has no true boat-only fact, so everything else is `unknown`.

A starting-area name is searched with a public, rate-limited route, `GET /places/search?q=`
(no token; 3 to 100 characters). It returns `{query, results: [{name, label, lat, lng, kind}],
attribution}`; `label` carries the region so two towns of one name can be told apart. `400` for
text that cannot be searched, `429` with `Retry-After` when asking too often (20 searches per
address per 5 minutes, and 30 lookups a minute that actually reach the source; an answer already
held costs none of the second), `503` when the source cannot be reached. Answers are cached on disk
(a month; a confirmed "no such place" a day) and requests to the source are spaced a second apart,
per its usage policy. Nothing in it is specific to a country.

A clear A or B on a pair is worth weight 4 and the questionnaire may put at most 6 on one
dimension (`DIMENSION_WEIGHT_CAP`); Both on orientation or explore is the midpoint at weight 1;
Both on size or small-fish interest seeds nothing. These are starting constants, not measured.

## Weather-behaviour notes (`barometric_pressure`)

`barometric_pressure` is a concept with no map layer. It gates the one line of angler
lore that comes with the weather: the weather facts (pressure, trend, deltas) go to
everyone, and the note about how fish are said to behave goes only to someone whose state
for this concept is `unseen` or `introduced`. `familiar` drops the note and keeps the facts.
It does not move `map.default_layer_density`.

- **Agent tool `get_conditions`** returns `pressure_note: {term_id, text, basis, source}` or
  `null`. Showing it records one `seen_on_map` event for `barometric_pressure`, so the
  profile's existing rule (5 sightings introduce, 50 make familiar) advances it. No new rule.
- **`GET /conditions`** returns `pressure_note` (the text, or `null`) with
  `pressure_note_term_id`, `pressure_note_basis` and `pressure_note_source`. It records
  nothing, since a panel refresh is not proof it was read: when you render the note, send
  `POST /profile/concept-events` with `kind: "seen_on_map"` yourself.
- Every note is worded as a rule of thumb that studies do not settle, never a promise of
  catch odds. `source` is `null` because no citable source was found for the pressure
  claims; it is never filled with an unchecked link. A steady trend has no note.
