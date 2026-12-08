# FishDex app

One app on top of the FishDex API, in the Lavish look. Plain files, no build step.

| Screen | Status |
|---|---|
| Map | Live. Rivers and spots from `/map/sections` and `/map/spots`, a tap opens `/map/spots/{id}`. Real Leaflet map on OpenStreetMap tiles. |
| Coach | Live. Talks to `POST /chat` (the `src/agent` coach). |
| Dex | Live collection from `/fishdex`; see collection usage below. Keeps the nearby species strip. |
| Anglers, Theme | Unchanged Lavish mockups, sample data. Connected later. |

What you pick on the map (a spot or a river) is shared state: it shows in the header, rides along as
context on every coach question, and drives the nearby species strip.

## Your collection

Open the Dex tab (`#dex`; old `#guide` links also open it) after signing in. It groups
the regional species pool and your confirmed catches by family, with completion counts.
Uncaught species show silhouettes even when an illustration is available. A confirmed
catch shows your photo first, then an approved illustration if the photo is missing or
unavailable, then the shared silhouette. Personal best lengths display in centimetres;
catches without a recorded length say so.

After logging and confirming a catch through the API, reload the app or reopen the Dex
tab to refresh the collection. Logging is not yet available in this client. Demo mode
keeps the nearby species records visible and asks you to sign in for your collection.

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
