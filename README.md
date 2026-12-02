# HoldingPattern

**Real-time analytics for Chennai airspace from open ADS-B data.** HoldingPattern rebuilds every flight around
Chennai International Airport (MAA) from aircraft transponder broadcasts. It finds holding patterns, go-arounds and
diversions, estimates the fuel burned while circling, measures arrival delay the way EUROCONTROL does, and predicts
that delay while the flight is still 100 NM out.

Built by S. Varun Vaibhav · The Flight Tech Labs.

<p align="center"><a href="reports/sample-chennai-skies-nov-2026.html"><b>Sample report: Chennai Skies, November 2026 →</b></a></p>

The project ships a responsive website (phone, tablet, desktop): **replays** of any recorded day or curated
incident, the insights and model views, and a **Connect live** button for the aircraft flying right now. It deploys
to Vercel as-is (static by default, live on demand), or runs as a full server with `hp serve`, which pushes the live
map over Server-Sent Events and predicts every arrival's delay.

## What a month of real data shows (1–30 November 2026)

| | |
|---|---|
| Aircraft-days scanned | 2.01 million (104 GB of adsb.lol history, streamed in under an hour) |
| Flights reconstructed within 100 NM | 19,040 (5,782 arrivals, 5,751 departures, 7,498 overflights) |
| Holding patterns flown by Chennai traffic | **101 holds, 816 minutes, by 99 flights (1.7% of arrivals)** |
| Fuel and CO₂ burned while holding | **14.7 t of fuel, 46.6 t of CO₂** (OpenAP estimate) |
| Median extra arrival time | 2.0 min (90th percentile 8.8 min); worst hour 14:00 IST |
| Go-arounds | 21, including three low approaches by a Blue Dart 757 on 30 Nov |
| Landing runway | 07 for 84% of arrivals (north-east monsoon winds) |

* **Diwali night, 8 November.** Smoke from fireworks disrupted Chennai's arrivals. The pipeline reconstructed, from
  transponder data alone, IndiGo 6E2002 (IGO2002, A321neo) descending to 10,500 ft 14 NM from the airport, entering a
  holding pattern 45 NM west at 11,000 ft for 41 minutes (5 laps, about 1.2 t of fuel), then giving up and diverting
  to Bengaluru, where it landed at 23:37 IST. It is the only diversion the detector flags all month.
* **Holding comes in waves, mostly to the west.** The heaviest days were 24 Nov (9 holds, 103 min), 14 Nov (14 holds,
  90 min) and 10 Nov (8 holds, 84 min). Three in four holds were flown west of the airport (bearings 225–315°),
  half of them within 33 NM.
* **Neighbours are not Chennai.** 52 more holds were flown by flights that did not land at Chennai, 40 of them over
  Tirupati. The detectors keep them out of Chennai's delay and diversion counts.

## Architecture

```mermaid
flowchart LR
  subgraph Live
    S[adsb.lol / airplanes.live API<br/>or your own readsb receiver] -->|hp ingest| K[(Redpanda<br/>adsb.positions)]
    K -->|hp process| P[Stream processor<br/>per-aircraft state]
    P --> C[(ClickHouse)]
    W[METAR<br/>aviationweather.gov] -->|hp metar-live| C
    C --> G[Grafana dashboard]
    K -->|hp serve| WEB[Web server<br/>FastAPI + SSE]
  end
  subgraph Batch
    H[adsb.lol daily history<br/>GitHub releases, ODbL] -->|hp backfill| R[raw traces near MAA]
    R -->|hp process-history| D[(DuckDB)]
    D -->|hp train| M[delay model +<br/>ASMA references]
    D -->|hp report| X[Chennai Skies<br/>HTML report]
    D -->|hp export-site| SS[Static site<br/>simulated live + replays]
  end
  M --> P
  D --> WEB
  WEB --> B[Browser: live map,<br/>replays, insights, model]
  SS --> B
```

* **One analysis path.** The stream processor keeps a rolling buffer per aircraft and, when a flight closes,
  runs the same `analyze_leg` function the batch pipeline uses. Replaying a real day through the live processor gives
  the same events as the batch run (`hp replay`).
* **Backfill without storing the archive.** A day of adsb.lol history is ~3.5 GB (66,000+ aircraft worldwide).
  `hp backfill` streams the tar from GitHub, decompresses traces in worker processes, pre-filters with a regex on the
  raw JSON and keeps only aircraft that came within 260 km of MAA (~33 MB a day). November 2026 streamed 104 GB in
  under an hour with three parallel streams.
* **Data time, not wall time.** The processor is driven by position timestamps, so a replay behaves like live
  operation, only faster (a full day of 326,000 positions replays in about 90 seconds).

## Quick start

```bash
pip install -e ".[all]"                       # Python 3.11+

# batch: one month of history -> flights, events, model, report
hp backfill --date 2026-11-01..2026-11-30     # streams adsb.lol releases, keeps traces near MAA
hp process-history --date 2026-11-01..2026-11-30
hp metar-history --start 2026-11-01 --end 2026-11-30   # optional: weather features
hp train
hp report --start 2026-11-01 --end 2026-11-30 --out reports/nov.html \
          --spotlight 2026-11-08T20:00/2026-11-09T06:00

# live: Redpanda + ClickHouse + Grafana + ingest/processor/METAR services
docker compose up -d --build                  # Grafana on http://localhost:3000

# live without Docker or Kafka (laptop / Raspberry Pi), stores to DuckDB
hp run-local --source adsblol
```

## The website

| View | What it shows |
|---|---|
| **Live** | Every commercial aircraft within 130 NM on a canvas map, coloured by phase (arriving, departing, holding, other), with trails, a live feed of landings, take-offs, holds, go-arounds and diversions, the airport state (arrivals and departures in the last hour, runway in use, median extra arrival time) and the model's prediction for each arrival as it crosses 100 NM, scored when it lands. Tap an aircraft for altitude, speed, track, vertical rate and its altitude profile. |
| **Replays** | Six curated incidents from November 2026 (the Diwali-night diversion, the afternoon holding waves, go-arounds) and any recorded day, with play, pause, 1–300× speed, a timeline marked with every hold, go-around and diversion, and "jump to" for each event. |
| **Insights** | The month in numbers and charts (holding minutes per day, extra arrival time by day and hour, holding by airline, the map of every hold), with a replay button on every hold, go-around and diversion. |
| **Model** | Error against baselines, what drives the prediction, predicted against actual for every test arrival, and a live scoreboard. |

```bash
hp serve                                  # a recorded day replayed in step with the clock (default, no network)
hp serve --live adsblol                   # real-time: polls the adsb.lol API
hp serve --live readsb                    # real-time: your own receiver's aircraft.json
hp serve --live kafka                     # real-time: the ingest topic (the docker-compose `web` service)
hp serve --replay-days 2026-11-08 --speed 30   # a recorded day, 30x
hp export-site                            # static build into ./site: simulated live + every replay, no server needed
```

The server is one process: a background `LiveHub` thread runs the same stream processor as the pipeline on the
chosen source, and the FastAPI app streams a tick every two seconds plus feed items over `GET /api/live/stream`
(SSE). Browsers dead-reckon aircraft between ticks, so the map moves smoothly. History comes from the DuckDB store
and the backfill: `GET /api/meta`, `/api/summary`, `/api/model`, `/api/replays/{id}`, `/api/days/{date}`,
`/api/window?start=&end=`, `/api/flights/{id}`, `/api/live/snapshot`, `/api/live/poll`, `/api/health` (OpenAPI docs
at `/api/docs`).
Replays are compact JSON: one flat integer list per aircraft with delta-coded time and position, about 1.5 MB
for a whole day at 30-second steps, cached on disk after the first request.

Deploying: import the repository into Vercel and press Deploy; `vercel.json` does the rest. The site is static by
default (insights, model, every replay, a recorded day on the clock). **Connect live** switches it to the aircraft
flying now: the page polls the deployment's `/api/live` function (one ADS-B snapshot per call, cached 4 s at the
CDN) and runs the detectors in the browser (`site/js/engine.js`), so nothing runs while nobody is connected.
Details and local runs, including Windows: [docs/DEPLOY.md](docs/DEPLOY.md). Replaying recorded days uses the
model trained only on 1–23 November, so predictions on later days are out-of-sample.

Every setting lives in `config/maa.yaml`; override any value with an environment variable such as
`HP_KAFKA__BOOTSTRAP=redpanda:9092` or `HP_HOLDING__MIN_TURN_DEG=330`. Another airport needs only a new YAML file
(runway ends from `data/ref`, see `scripts/fetch_ref.sh`) and a basemap from `scripts/make_basemap.py`.

## How the detectors work

| Event | Rule (defaults in `config/maa.yaml`) |
|---|---|
| **Holding pattern** | Resample the airborne track to 5 s and unwrap the ground track. A lap is a window where the net turn reaches 340° within 12 minutes, the box around it stays under 32 km and the aircraft ends within 9 km of where it started. Laps in the same direction less than 150 s apart merge into one hold, classed as *racetrack* (straight legs) or *orbit*. Downwind-base-final, trombones and S-turns never reach 340° net. |
| **Landing / take-off** | Last airborne fix within 9 km and 1,500 ft of the airport followed by ground fixes (or first airborne fix after them). Receivers often miss the roll, so touchdown and lift-off are interpolated from the descent or climb rate across the gap. Runway: heading and cross-track of the fast ground roll against the runway centrelines, falling back to the final approach or initial climb. |
| **Go-around** | Below 1,200 ft within 12 km of the runway at approach speed (≥ 90 kt at the low point, median ≥ 100 kt before it), descending into it, then a climb of 600 ft or more without stopping on the ground. Departures and taxi glitches fail the speed and descent checks. |
| **Suspected diversion** | Set up for MAA (descending and inbound below 12,000 ft within 25 NM, or holding nearby) and then left beyond 45 NM without landing. A hold only counts when MAA is the nearest major airport to it, which keeps Tirupati traffic (holding 40–80 NM from Chennai) from being called Chennai diversions. |
| **Emergency code** | Squawk 7500/7600/7700 or an emergency status held for at least 30 s (shorter blips are usually dial-through mistakes). |

**Extra arrival time (additional ASMA time).** For every arrival: the time from crossing the 100 NM (and 40 NM) ring
to touchdown, minus an unimpeded reference. The reference is the 20th percentile of transit times for flights with the
same entry sector, landing runway and wake class, falling back to coarser groups when a group has fewer than 8 flights.
This follows EUROCONTROL's arrival sequencing and metering area indicator.

**Fuel and CO₂ while holding.** OpenAP (TU Delft's open aircraft performance model) integrates fuel flow over each
hold, using true airspeed from the indicated airspeed in the trace where present and an aircraft mass of 90% of maximum
landing weight. CO₂ is 3.16 kg per kg of fuel. Types OpenAP lacks (such as the ATR 72) use its nearest synonym and are
marked as such.

## Delay model

When an arrival crosses 100 NM inbound, the processor predicts its extra arrival time and (when enough holds exist)
the probability it will hold. Features are only things known at that moment: aircraft within 100 and 40 NM, arrivals
already inbound, aircraft holding right now, landings and departures in the last hour, active runway, entry sector,
wake class, local time, and METAR weather when loaded. Training uses a time-based split (first 75% of the period to
train, last 25% to test) so the model is never scored on days it has seen.

| Test period: 23–30 Nov (1,441 arrivals) | Mean absolute error |
|---|---|
| Training median (best constant) | 3.04 min |
| Median for the hour of day | 2.87 min |
| **HoldingPattern model** (gradient boosting) | **2.44 min (15% better)** |

* The number of arrivals already inbound is by far the strongest input, followed by time of day and entry direction.
* Hold probability: ROC AUC 0.78 on the test week (22 holding arrivals).
* **The live path, scored out of sample:** replaying 29–30 Nov through the stream processor with the model trained
  only on data before 23 Nov gives 2.83 min mean absolute error on 296 live predictions, against 3.15 min for the
  constant baseline. The live processor starts cold and uses descending traffic as its inbound count, hence the gap
  to the batch figure.
* Weather was not used in this run (the METAR APIs were unreachable from the build environment); `hp metar-history`
  adds wind, visibility, rain, thunderstorm and haze features.

## Repository layout

```
config/maa.yaml               airport, runways, thresholds, sources, Kafka/ClickHouse settings
src/holdingpattern/
  sources/history.py          adsb.lol release streaming + region filter + readsb trace parser
  sources/live.py             adsb.lol / airplanes.live / readsb pollers (ADSBx v2 schema)
  processing/tracks.py        cleaning, altitude/height, airport geometry, leg segmentation
  processing/detect.py        landing, take-off, holding, go-around, diversion, emergency detectors
  processing/analyze.py       per-flight analysis, airline and wake class, ASMA ring crossings
  processing/batch.py         day-by-day backfill processing with flights stitched across midnight
  processing/stream.py        live stream processor (rolling buffers, live hold laps, predictions)
  processing/kpi.py           unimpeded references and additional ASMA time
  enrich/fuel.py, metar.py    OpenAP fuel/CO2, METAR decoder + fetchers
  ml/                         features (shared by training and live), training, inference
  storage/                    shared schema, DuckDB and ClickHouse stores
  report/                     server-side SVG charts + Jinja template for the HTML report
  web/hub.py                  live hub: runs the stream processor on a source, builds ticks and the feed
  web/server.py               FastAPI app: REST API, SSE live stream, static website
  web/replays.py, data.py     compact replays of recorded windows and days; insights/model for the API
  web/export.py               static build (simulated live + replays) into site/
  web/static/                 the website: vanilla JS modules, canvas map, browser live engine, no external requests
site/                         the built website that Vercel serves (hp export-site rewrites it)
api/live.js                   Vercel Function behind "Connect live": one ADS-B snapshot per call
scripts/vercel-build.mjs      Vercel build step; vercel.json and .vercelignore configure the project
  bus/                        Redpanda/Kafka and in-memory buses
grafana/                      provisioned ClickHouse datasource + live dashboard
tests/                        35 tests on synthetic trajectories, parsers, KPIs, both pipelines and the website
```

## Testing

```bash
pytest -q
```

The suite flies synthetic aircraft through racetrack holds, orbits, S-turns, trombones, straight-in approaches,
go-arounds and departures, checks runway assignment for each runway, the trace and API parsers, the METAR decoder,
the ASMA references, DuckDB round trips, and the stream processor end to end (live hold flag, closure, airport state).
The website tests check the replay encoding against a Python twin of the browser decoder, run a recorded day
through the live hub, call every API endpoint and build the static site.
The ClickHouse DDL and every Grafana query were also run against an embedded ClickHouse engine (chDB).

## Data, licences and responsible use

* Flight data: [adsb.lol](https://adsb.lol) open data, **ODbL 1.0**. Credit adsb.lol, and publish any derived
  database under ODbL too. The live API is free and keyless; poll politely (default every 5 s).
* Airports and runways: [OurAirports](https://ourairports.com) (public domain). Basemap: Natural Earth (public domain).
* Weather: aviationweather.gov (live) and the Iowa Environmental Mesonet archive (history).
* HoldingPattern reports commercial traffic only: airline-style callsigns, military aircraft excluded, nothing about
  private owners.
* Running your own receiver in India: customs has asked hobbyists for a WPC licence when importing receivers. Check the
  current WPC rules before putting up an antenna. The software works without any hardware.

## Limits

Coverage depends on volunteer receivers, so some flights are partial or missing (about 190 of Chennai's ~235 daily
arrivals were reconstructed). Diversions are inferred from tracks, not airline data. Fuel numbers are model estimates.
The live stack is built and configured here, but its container images and live APIs could not be reached from the
build environment, so the live path was verified by replaying real days through the stream processor rather than
against the running services.
