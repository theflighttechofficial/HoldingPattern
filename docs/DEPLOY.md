# Deploying and running HoldingPattern

## Publish on Vercel

What you get: one link. By default the site is static: insights, the model, a replay of every recorded day and
incident, and a recorded day playing in step with the clock in Chennai. Press **Connect live** (top right) and
the page switches to the aircraft flying around Chennai right now. Press **Disconnect**, or leave the tab hidden
for five minutes, and it goes back to static. Nothing runs while nobody is connected.

1. Put this folder on GitHub. With GitHub Desktop: *File > Add local repository*, then *Publish repository*.
   Or from a terminal:

   ```bash
   git init -b main
   git add .
   git commit -m "HoldingPattern"
   gh repo create holdingpattern --public --source=. --remote=origin --push
   ```

2. On https://vercel.com/new, import the repository and press **Deploy**. Leave every setting as it is:
   `vercel.json` already tells Vercel how to build and serve the project.

3. Open the production URL. Every later `git push` redeploys automatically.

How the pieces fit:

| Path | Role |
|---|---|
| `site/` | The prebuilt static site (HTML, CSS, JavaScript and the JSON data for insights, model and replays) |
| `scripts/vercel-build.mjs` | Vercel's build step: checks `site/`, copies it to `dist/` and switches on the Connect button |
| `api/live.js` | Vercel Function behind Connect: fetches one snapshot of aircraft from adsb.lol (airplanes.live as a fallback) and returns it compactly. No query: 130 NM around Chennai. `?lat=&lon=&r=`: around the focused airport (cached 4 s). `?tile=0..14`: one 250 NM circle of the India sweep (cached 20 s) |
| `api/metar.js` | Vercel Function for the browser forecast: the last four hours of Chennai (VOMM) METARs from aviationweather.gov, cached 10 minutes at the CDN |
| `site/js/predict.js`, `site/data/model-trees.json` | The trained models as plain trees (written by `hp export-model`) and the code that evaluates them in the browser: forecast, likely range, hold chance, fuel, CO2 and reasons |
| `site/js/engine.js` | Runs in the browser while connected: flight phases, landings and take-offs with runway, holding patterns, go-arounds and emergency squawks, each attributed to the nearest Indian airport, from the snapshots it collects |
| `site/js/store.js`, `site/data/india/snapshot.json` | The static data shown when nobody is connected; live sessions merge newer data into it (kept in the visitor's browser) |
| `vercel.json`, `.vercelignore` | Build command, output folder, function settings and cache headers; the Python pipeline is not uploaded |

Live mode shows real positions and detections, and forecasts every Chennai arrival in the browser as it crosses
100 NM (the **Arrivals** tab). The traffic counts the model uses build up from the moment you connect, so forecasts
in the first hour of a session are marked as less accurate. The full Python server below keeps that history.

To change the data sources, set the environment variable `LIVE_SOURCES` in the Vercel project (for example
`airplaneslive,adsblol`) and redeploy.

### Refreshing the India reference data and the static snapshot

```bash
python scripts/make_india_data.py            # airports, runways, navaids (OurAirports) and coastlines (Natural Earth)
node scripts/update-static.mjs --minutes 15  # record the India sweep and merge it into data/india/snapshot.json
```

Both write into `src/holdingpattern/web/static/data/` and `site/data/`. Commit `site/` and push to redeploy. To keep
the published snapshot fresh, run the second command on a schedule (a cron job, or a CI workflow that commits the
file); visitors' browsers already update their own copy whenever they connect live.

### Refreshing the recorded data

The data in `site/` comes from the Python pipeline. To rebuild it for other days:

```bash
hp backfill --date 2026-12-01..2026-12-07
hp process-history --date 2026-12-01..2026-12-07
hp train
hp export-site            # rewrites site/, including site/data/model-trees.json
hp export-model           # also writes models/model-check.json for the CI check
node scripts/check-model.mjs
git add site models && git commit -m "New data" && git push
```

## Run it on your computer

Python 3.11 or newer; run `hp` from this folder.

```powershell
# Windows (PowerShell)
python -m venv .venv
.venv\Scripts\Activate.ps1        # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -e ".[web]"
hp serve --live adsblol           # http://localhost:8000, real-time, with model predictions
```

On macOS or Linux use `python3 -m venv .venv && source .venv/bin/activate`, then the same commands.

| Command | What it does |
|---|---|
| `hp serve --live adsblol` | the full server on the live feed: map pushed over Server-Sent Events, model predictions for every arrival |
| `hp serve --live airplaneslive` | the same with the airplanes.live API |
| `hp serve --live readsb` | the same from your own receiver's `aircraft.json` |
| `hp serve` | replays 30 Nov 2026 in step with the clock (needs the raw traces: `hp backfill --date 2026-11-30`) |

To preview exactly what Vercel serves: `node scripts/vercel-build.mjs`, then `cd dist` and
`python -m http.server 8080`. The Connect button needs the `/api/live` function, which `npx vercel dev` runs locally.

## The full pipeline with Docker Compose

```bash
docker compose up -d --build
```

This starts Redpanda, ClickHouse, Grafana and the ingest, processor, METAR and web services. The website is on
http://localhost:8000 and Grafana on http://localhost:3000.
