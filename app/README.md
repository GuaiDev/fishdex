# FishDex app

One app on top of the FishDex API, in the Lavish look. Plain files, no build step.

| Screen | Status |
|---|---|
| Map | Live. Rivers and spots from `/map/sections` and `/map/spots`, a tap opens `/map/spots/{id}`. Real Leaflet map on OpenStreetMap tiles. Personal map controls are described below. |
| Coach | Live. Talks to `POST /chat` (the `src/agent` coach). |
| Field guide | Mockup, plus a live strip of the species on record near the picked place. |
| Anglers, Theme | Unchanged Lavish mockups, sample data. Connected later. |

What you pick on the map (a spot or a river) is shared state: it shows in the header, rides along as
context on every coach question, and drives the field guide strip.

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

The server is rooted at the repo root on purpose: the app loads Leaflet, the Fraunces font and the
unchanged mockups straight from `design/lavish/`.
