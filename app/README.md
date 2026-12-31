# FishDex app

One app on top of the FishDex API, in the Lavish look. Plain files, no build step.

| Screen | Status |
|---|---|
| Map | Live. Rivers and spots from `/map/sections` and `/map/spots`, a tap opens `/map/spots/{id}`. Real Leaflet map on OpenStreetMap tiles. Personal map controls are described below. |
| Log | Live. Saves a trip (catch or blank) to `POST /log-trip`, or `/log-trip/photo` with a photo. Place from the map or the phone, optional start/stop timer, species picked from `GET /fishdex`. |
| Coach | Live. Talks to `POST /chat` (the `src/agent` coach). |
| Trips | Live for signed-in users. Browse logged outings and open a trip to view its details or change its rating. |
| Account | Live for signed-in users, opened from the name in the header. Shows your username and today's usage, links to attributions and the privacy note (`GET /privacy`, public; also linked from the connect dialog), the feedback control, and the explore dial from `/profile` (marked "Set by you" when you set it; save or clear it here). **Your answers** lists what you told the signup questions (`GET /profile/questionnaire`) and opens the same one-question-at-a-time flow, starting at its editable summary, to change any of them (the starting-area question can be answered by searching for a town, lake or river by name, `GET /places/search`, as well as by tapping the map or sharing a location; the order each this-or-that pair was shown in is sent with the answers) (`PUT /profile/questionnaire`; saving makes a new answer version and updates the starting values the answers seed, but never a slider setting you made yourself). Sign out calls `POST /auth/logout`, forgets the token and opens the connect dialog. A revoked token lands there too. Demo mode asks you to sign in. |
| Dex | Live collection from `/fishdex`; see collection usage below. Keeps the nearby species strip. |

What you pick on the map (a spot or a river) is shared state: it shows in the header, rides along as
context on every coach question, and drives the nearby species strip.

Trips lists the latest 50 logged outings, newest logged first (not by outing date).
An outing without recorded catches reads "no fish". Open one to see catches, the stored
conditions snapshot, start and end times, notes, and a reflection when available; missing
details are marked as unrecorded or unavailable. Choose a rating to save it, or "Not rated"
to clear it. Saved ratings appear on reload. Refresh reloads the trips; demo mode asks you
to sign in.

## Your collection

Open the Dex tab (`#dex`; old `#guide` links also open it) after signing in. It groups
the regional species pool and your confirmed catches by family, with completion counts.
Uncaught species show silhouettes even when an illustration is available. A confirmed
catch shows your photo first, then an approved illustration if the photo is missing or
unavailable, then the shared silhouette. Personal best lengths display in centimetres;
catches without a recorded length say so.

After logging and confirming a catch through the API, reload the app or reopen the Dex
tab to refresh the collection. Demo mode
keeps the nearby species records visible and asks you to sign in for your collection.

## My map

When signed in, turn on **Mine** on the Map tab to show your pins and faint dots for
logged stops that are not linked to a pin. Hold a point on the map (or right-click
with a mouse), enter a name, and choose **Save pin**. Tap an unpinned stop to
choose **Pin this spot**, or link it to one of the nearby pins offered in its sheet.

Tap a pin to see its visit and catch facts, current conditions with sources and
ages, and the conditions match indicator. Stale readings are crossed out and
labelled. The match panel explains when there are too few rated trips to compare.
Under **Linked trips**, use **Undo link** and **Link again** to change a stop's link;
failed link changes show an inline error and can be retried.

For remaining beta work and integration status, see [P3.3 in the beta plan](../PLAN.md).

## Run it

```
make serve                                   # the API, http://localhost:8000
uv run python -m src.cli.main token          # prints a token (valid 90 days)
make app                                     # this app, http://localhost:8765/app/
```

Open http://localhost:8765/app/ and paste the token (or a friend's invite code). The address and token
are kept in the browser. A link like `http://localhost:8765/app/?token=...` (or `#token=...`) is removed
from the address bar, then the app shows which account the token belongs to and signs in only if you
confirm. `?api=` is honoured only for `localhost` or the server this build was configured for, and a
saved token is dropped if the server address changes.

The coach needs `ANTHROPIC_API_KEY` in `.env`, as for `make run`. Without it the coach shows the
server's own message as an error.

The server is rooted at the repo root on purpose: the app loads Leaflet and the Fraunces font
straight from `design/lavish/`. The app embeds no mockup pages.
