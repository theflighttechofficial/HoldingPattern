# HoldingPattern

> **See every holding pattern over India as it happens, from open ADS-B data, and measure what it costs.**

**Live site: [holding-pattern-two.vercel.app](https://holding-pattern-two.vercel.app/)**

HoldingPattern rebuilds flights from aircraft transponder broadcasts collected by volunteer receivers. It finds
holding patterns, go-arounds and diversions at every Indian airport, shows who is coming in (airline, aircraft type,
distance, altitude), and draws each airport's runways, approach paths, radio navaids and the routes aircraft
actually fly. For Chennai International Airport (MAA) it goes deeper: a month of recorded replays, fuel and CO₂
burned while circling, arrival delay measured the way EUROCONTROL does, and a model that predicts that delay while
the flight is still 100 NM out.

Built by S. Varun Vaibhav · [The Flight Tech Labs](https://theflighttechlabs.vercel.app/) · [Portfolio](https://lumisphere-nine.vercel.app/).

<p align="center"><img src="docs/screenshots/india-live.png" alt="The HoldingPattern world map zoomed to India: Indian airports, live aircraft coloured by phase, and the airport panel for Chennai" width="100%"></p>

<p align="center"><a href="reports/sample-chennai-skies-nov-2026.html"><b>Sample report: Chennai Skies, November 2026 →</b></a></p>

The project ships a responsive website (phone, tablet, desktop) with a world map, a searchable explorer for all
159 Indian airports, **replays** of any recorded Chennai day or curated incident, the insights and model views, and a
**Connect live** button for the aircraft flying right now. It deploys to Vercel as-is (static by default, live on
demand), or runs as a full server with `hp serve`, which pushes the live map over Server-Sent Events and predicts
every arrival's delay.

## Why HoldingPattern exists

A holding pattern is an aircraft flying racetrack laps in the sky because the runway cannot take it yet. Every lap
burns fuel, puts CO₂ into the air and adds minutes to a passenger's journey, yet nobody publishes how often it
happens at Indian airports, where, or for how long. Airlines and air navigation service providers have the numbers;
the public does not. The aircraft, however, broadcast their positions in the clear twice a second, and volunteers
around the country pick those broadcasts up and share them. HoldingPattern is built on a handful of convictions about
what to do with that.

1. **Open data, open method.** Every input is free to use and every rule is written down. Positions come from
   [adsb.lol](https://adsb.lol) (ODbL), airports, runways and navaids from OurAirports, coastlines from Natural Earth
   (both public domain). There are no paid APIs, no map tiles and no keys. Anyone can rerun the whole month and get
   the same numbers.
2. **Measure, don't guess.** A hold is a hold because the track turned through 340° inside 12 minutes in a compact
   area, not because it looked loopy. Each detector is a rule with its thresholds in `config/maa.yaml`. Arrival delay
   follows EUROCONTROL's published ASMA method. The model is scored only on days it never saw, against baselines a
   sceptic would propose first.
3. **One analysis path.** The same detector code runs on a month of history, on the live stream processor and, as a
   JavaScript twin, in the visitor's browser. A replayed day through the live path gives the same events as the batch
   run, so live numbers and published numbers can be compared.
4. **Static by default, live on demand.** A public website about airspace should cost nothing when nobody is looking.
   The site is plain files until someone presses **Connect live**; then the browser does the detection itself. What a
   live session sees is written back into the static data (in the browser, and by the snapshot script for the
   published copy), so the static view is always the most recent picture anyone recorded, never a placeholder.
5. **Say what it is, and what it is not.** The approach chart is a schematic drawn from runway coordinates, labelled
   *not for navigation*, with a link to the official AIP charts. Entry gates are derived from tracks and called that,
   not passed off as published waypoints. A diversion is "suspected" until the aircraft lands somewhere else. Coverage
   gaps are reported, not papered over.
6. **Respect the people in the data.** Only airline-style callsigns are shown. Military aircraft, VIP flights and
   private owners are filtered out before anything is stored or drawn. The free ADS-B APIs are polled politely, with
   back-off when they say no.

## Screenshots

| | |
|---|---|
| ![Chennai terminal area on a recorded day, with arrivals in blue, departures in green and the Coming in list naming airline and aircraft type](docs/screenshots/chennai-terminal.png) | ![Search results for an airport, flights, an airline and an aircraft type](docs/screenshots/search.png) |
| **Chennai terminal area.** Arrivals blue, departures green, holds orange. The panel lists who is coming in with airline, type, distance, altitude and an estimate at current speed. | **Search.** Airports by code, name or city; flights by callsign or flight number (6E 2002); airlines; aircraft types; recorded holds; navaids. Press `/` to start typing. |
| ![Approach chart dialog: runways with extended centrelines and mile ticks, navaids and a 3 degree glide path table](docs/screenshots/approach-chart.png) | ![Navaids and observed entry gates around an airport](docs/screenshots/navaids.png) |
| **Approach chart.** Extended centrelines with a tick every mile, the runway in use (live or last recorded), aircraft on final, nearby VOR/NDB/DME with frequencies, and a 3° glide-path table. | **Navaids and waypoints.** Radio navaids within 60 NM with frequency and bearing, plus entry gates derived from where recorded arrivals crossed 40 NM. |
| ![Bengaluru airport panel showing static data: last recorded traffic counts and the arrivals that were coming in](docs/screenshots/airport-panel.png) | ![Replay of the Diwali-night diversion: a five-lap hold west of Chennai](docs/screenshots/replay-diwali.png) |
| **Any Indian airport.** Bengaluru, not connected: the last recorded picture with its age, and who was coming in (airline, flight number, type, distance). Live when connected. | **Replays.** The Diwali-night diversion: IGO2002 holds five laps at 11,000 ft, then turns for Bengaluru. |
| ![Arrivals board during the Diwali replay: each arrival with its forecast extra minutes, likely range, chance of holding, the inputs that moved it and its next departure from MAA](docs/screenshots/arrivals-board.png) | ![Judge mode: IGO2002 starts holding 45 NM west of Chennai while a caption explains what the forecast said and what the weather was](docs/screenshots/judge-mode.png) |
| **Arrivals board.** Every arrival forecast at 100 NM: extra minutes, likely range, chance of holding, the three inputs that moved it and the next departure from MAA, scored against the actual landing and take-off. | **Judge mode.** One click replays Diwali night at 30x and walks through the IGO2002 hold with captions: what the forecast said at 100 NM, the weather, the hold and the diversion. |

<p align="center"><img src="docs/screenshots/mobile.png" alt="HoldingPattern on a phone: map above, airport panel below, tab bar at the bottom" width="300"> <img src="docs/screenshots/arrivals-phone.png" alt="The Arrivals board on a phone: forecast, likely range, chance of holding and next departure for each arrival" width="300"></p>

## The India explorer

The map covers the whole world (Web Mercator, drawn on a canvas from Natural Earth coastlines at three levels of
detail) and knows every Indian airport with an ICAO code, scheduled service or an IATA code: 159 airports, their
runway ends and 318 radio navaids in and around India.

* **Find anything.** The search box takes an airport code (BLR, VOBL), a city or name ("Pune"), a flight
  ("IGO2002" or "6E 2002"), an airline ("Akasa"), an aircraft type ("A320neo", "B738"), a navaid ident ("MMV") or
  "hold". Choosing an airport flies the map there and opens its panel; an airline or a type filters the map and lists
  the matching flights.
* **Holding patterns, everywhere.** Holds in progress are marked on the map at any zoom with an orange racetrack, and
  airports with aircraft holding get an orange dot, so a hold over Guwahati can be spotted from the India view. Holds
  are attributed to the nearest airport within 80 NM. Recorded holds stay on the map and in the panel (newest first,
  30 days, up to 60 per airport), each one clickable to fly to it and draw its path.
* **Who is coming in.** For the airport in focus: arrivals and departures with airline name, flight number, aircraft
  type (ICAO designator and full name), distance, bearing, altitude and an estimate at current ground speed, plus
  bars for the airline and type mix that filter the map when clicked.
* **Approach charts, waypoints and routings.** Each airport has a dialog with three tabs. *Approach*: runways,
  extended centrelines to 10 NM with mile ticks, runway in use, aircraft on final, nearby navaids, and a 3° glide-path
  altitude table for every runway end. *Navaids & waypoints*: VOR, DME, NDB and TACAN within 60 NM with frequency,
  bearing and distance, and the entry gates arrivals actually use. *Routes*: recorded arrival tracks into the airport,
  grouped by the direction they came from, with runway and aircraft type. Approach paths, routes, holds and navaids are
  also map layers (the layers button).
* **Larger map.** On a desktop the full-screen button hides the panel; the IN and globe buttons jump to India or the
  whole world.

Official charts, STARs and SIDs for Indian airports are published in the
[AAI eAIP](https://aim-india.aai.aero/); the dialog links there. Named RNAV waypoints and procedures are not part of
the open data used here, which is why HoldingPattern shows what aircraft actually flew instead.

### Live and static data

```mermaid
flowchart LR
  B[Bundled snapshot<br/>data/india/snapshot.json] --> S[(Static store<br/>in the browser)]
  L[localStorage<br/>earlier live sessions] --> S
  S --> P[Airport panels,<br/>holds, routes, charts]
  C[Connect live] --> A["/api/live<br/>focus area + India sweep"]
  A --> E[engine.js<br/>in the browser]
  E --> P
  E -- every 30 s --> S
  E -- on disconnect --> S
  U[scripts/update-static.mjs<br/>scheduled] --> A2["/api/live tiles"] --> E2[engine.js in Node] --> B
```

* **Not connected:** every airport shows static data, the last picture recorded there (traffic counts, inbound list,
  airline and type mix, runway in use, recorded holds and arrival routes) with its age. The Chennai traffic keeps
  replaying a recorded day in step with the clock, through the same detectors and model as the server.
* **Connected:** the browser asks the deployment's `/api/live` function for one area every 2 seconds: the focused
  airport's surroundings every 6 seconds and, in between, the next of 15 overlapping 250 NM circles that cover every
  Indian airport (each revisited about every 45 seconds). The free ADS-B APIs refuse bursts, so the page backs off
  when refused and the CDN caches tiles for 20 seconds, keeping the upstream load under one request a second however
  many people watch. Choose **This airport** in the banner for a lighter feed of the focused area every 5 seconds.
* **Static data updates itself.** Every 30 seconds, and when you disconnect, the live engine condenses what it saw
  into the static store's format and merges it in: the traffic picture is replaced by the newer one, holds and routes
  accumulate. The browser keeps the result in localStorage. `node scripts/update-static.mjs` does the same from
  Node (the same function, engine and merge) and rewrites the bundled snapshot; run it on a schedule and redeploy to
  refresh the published copy.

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
| **Judge mode** | The orange button in the header (or `#judge` in the address). Replays Diwali night, 8 November 2026, from 22:00 IST at 30x with the Arrivals board's forecasts on screen, then jumps to IGO2002's hold and follows it with captions built from the data: where and how high it holds, what the model forecast when the flight crossed 100 NM (it missed this one), the METAR, how long it held, the fuel and the diversion to Bengaluru. It ends with links to the Arrivals board and the Model page. The replay, start time, jump time, speed and flight are set under `web.judge` in `config/maa.yaml`. |
| **Live** | A world map with every Indian airport, a search box, and the airport panel for the airport in focus (live or static, see [The India explorer](#the-india-explorer)). For Chennai: every commercial aircraft within 130 NM on a canvas map, coloured by phase (arriving, departing, holding, other), with trails, a live feed of landings, take-offs, holds, go-arounds and diversions, the airport state (arrivals and departures in the last hour, runway in use, median extra arrival time) and the model's prediction for each arrival as it crosses 100 NM, scored when it lands. Tap an aircraft for altitude, speed, track, vertical rate and its altitude profile. |
| **Arrivals** | After **Connect live**: every MAA arrival as it crosses 100 NM, with callsign, airline, type, distance now, the forecast extra minutes and its likely range, the chance of holding, the three inputs that moved the forecast most and when the aircraft will take off from MAA again. When the aircraft lands, the actual extra time and the error appear (and the actual departure when it leaves), and the tiles keep a running mean absolute error and the share of actuals inside the range. Works on a phone. |
| **Replays** | Six curated incidents from November 2026 (the Diwali-night diversion, the afternoon holding waves, go-arounds) and any recorded day, with play, pause, 1–300× speed, a timeline marked with every hold, go-around and diversion, and "jump to" for each event. |
| **Insights** | The month in numbers and charts (holding minutes per day, extra arrival time by day and hour, holding by airline, turnaround per airline, the map of every hold), with a replay button on every hold, go-around and diversion. |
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
default (insights, model, every replay, a recorded day on the clock, static data for every Indian airport).
**Connect live** switches it to the aircraft flying now: the page polls the deployment's `/api/live` function (one
ADS-B snapshot per call: `?lat=&lon=&r=` for the focused airport, cached 4 s at the CDN, or `?tile=0..14` for the
India sweep, cached 20 s) and runs the detectors in the browser (`site/js/engine.js`), so nothing runs while nobody
is connected.
The forecast runs in the browser too. `hp export-model` writes every tree of the trained models (median, 10th and
90th percentile, hold chance, hold minutes and the LightGBM twin used for the reasons) to
`site/data/model-trees.json`, and `site/js/predict.js` evaluates them on the same features the Python processor
computes, with the Chennai METAR from the deployment's `/api/metar` function (cached 10 minutes at the CDN).
`node scripts/check-model.mjs` scores every test arrival in both languages and fails if any forecast differs by
0.01 min or more; CI runs it on the committed model.
Details and local runs, including Windows: [docs/DEPLOY.md](docs/DEPLOY.md). Replaying recorded days uses the
model trained only on 21 October to 2 December, so predictions on later days are out-of-sample.

Reference layers for the India explorer are built by `python scripts/make_india_data.py` (OurAirports airports,
runways and navaids; Natural Earth land at 1:110m and 1:50m) into `src/holdingpattern/web/static/data/`, and the
static snapshot by `node scripts/update-static.mjs --minutes 15`. Both also write into `site/data/`.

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

The model is trained on 21 October to 15 December 2026 (10,870 arrivals; the archive's days are UTC days, so the
last one ends at 05:30 IST on 16 December, and the periods below are in IST). Before 21 October the volunteer receivers
missed most low-level traffic near Chennai: fewer than half of each day's landings and take-offs were detected,
which makes the traffic counts wrong, so `model.data_start` in `config/maa.yaml` leaves those days out.

| Test period: 2–16 Dec (2,718 arrivals) | Mean absolute error |
|---|---|
| Training median (best constant) | 3.02 min |
| Median for the hour of day | 2.77 min |
| **HoldingPattern model** (gradient boosting) | **2.32 min (16% better)** |

* The number of arrivals already inbound is by far the strongest input, followed by aircraft within 40 NM, time of
  day and the recent extra minutes.
* Hold probability: ROC AUC 0.87 on the test period (28 holding arrivals).
* **The live path, scored out of sample** (an earlier model, trained on 1–23 November): replaying 29–30 Nov through
  the stream processor gave 2.83 min mean absolute error on 296 live predictions, against 3.15 min for the constant
  baseline. The live processor starts cold and uses descending traffic as its inbound count, hence the gap to the
  batch figure.
* `hp metar-history` loads the Chennai METAR archive, which adds wind, gusts, crosswind, visibility, ceiling, rain,
  thunderstorm and haze or smoke as inputs. They barely help (see the table).

### Results at a glance

Trained on 21 October to 15 December 2026, every figure scored out of sample. Full figures are in
`models/metrics.json`.

| What | How it is scored | Model | Baseline |
|---|---|---|---|
| Extra arrival time, test period 2–16 Dec | MAE, 2,718 arrivals | **2.32 min** (16.3% better) | 2.77 min (median for the hour of day) |
| Extra arrival time, rolling 4 weeks (19 Nov to 16 Dec) | MAE, 5,298 arrivals, retrained before each week | **2.31 min** (16.2% better), better in each of the 4 weeks | 2.75 min (median for the hour of day) |
| Likely range (p10 to p90) | share of actual values inside, aim 75–85% | **79.1%**, 7.3 min wide on average | |
| Chance of holding | ROC AUC and Brier score, rolling 4 weeks, 67 holds in 5,298 arrivals | **0.84** and 0.0110 | Brier 0.0125 for the base rate (12% skill) |
| Expected holding minutes | MAE, rolling 4 weeks | **0.16 min** | 0.22 min (mean) |
| Weather inputs (METAR) | MAE with and without them, rolling 4 weeks | 2.309 min with, 2.315 min without: **0.006 min gain** | |
| Wet hours (rain or thunderstorm) | MAE, 613 arrivals | **2.63 min** | 3.17 min (hour of day) |
| Dry hours | MAE, 4,685 arrivals | **2.27 min** | 2.70 min (hour of day) |
| Turnaround (minutes on the ground) | MAE, 2,408 turnarounds | **22.3 min** (16% better) | 26.7 min (median per airline and type) |
| Next take-off, forecast at 100 NM | MAE | **22.4 min** | 27.0 min |
| Takes off again within 6 hours | ROC AUC and Brier score | **0.94** and 0.049 | |

The model is weakest where it matters most: holds are rare (about 1% of arrivals), and November's only diversion,
on Diwali night, is a miss. Even this model, which saw that night in training, gives IGO2002 +3.2 minutes and under
1% chance of holding at 100 NM; it then held for 41 minutes and diverted. Judge mode shows this miss on purpose.

### Turnaround: when will it take off again?

Every landing is paired with the same airframe's next take-off from Chennai, matched by its ICAO transponder
address, when that take-off comes within 6 hours and before the aircraft lands again. From 21 October to 15 December
2026, 88.6% of 10,907 landings pair (median 75 minutes on the ground; most of the rest are night stops). `hp train` writes 50
random pairs to `models/turnaround_spot_check.csv` with local times, for checking by hand.

At 100 NM, together with the delay forecast, a second model forecasts the minutes on the ground from the forecast
extra minutes, the airline (callsign prefix), aircraft type, wake class and the local time and weekday of the
expected landing, and a classifier gives the chance the aircraft takes off again within 6 hours. The expected
landing (100 NM time + unimpeded time + forecast extra minutes) plus the time on the ground is the next take-off
shown on the Arrivals board ("Next departure from MAA: likely 23:40"); it is scored when the aircraft takes off.

| Test period: 2–16 Dec (2,408 turnarounds) | Mean absolute error |
|---|---|
| Median turnaround per airline and type | 26.7 min |
| **Turnaround model** | **22.3 min (16% better)** |
| Next take-off forecast at 100 NM, model vs medians | 22.4 vs 27.0 min |
| Takes off again within 6 hours (ROC AUC) | 0.94 |

Trailing medians of recent turnarounds (same airline and type over 7 days, the airport over 3 hours) were tried
as extra inputs and did not help (22.35 against 22.33 min), so they are reported in `metrics.json` but not used.
The Insights page lists turnaround per airline and type.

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
  ml/turnaround.py            landing -> next take-off pairing and the turnaround forecast
  storage/                    shared schema, DuckDB and ClickHouse stores
  report/                     server-side SVG charts + Jinja template for the HTML report
  web/hub.py                  live hub: runs the stream processor on a source, builds ticks and the feed
  web/server.py               FastAPI app: REST API, SSE live stream, static website
  web/replays.py, data.py     compact replays of recorded windows and days; insights/model for the API
  web/export.py               static build (simulated live + replays) into site/
  web/static/                 the website: vanilla JS modules, canvas map, browser live engine, no external requests
    js/map.js                 world map (Web Mercator canvas): coastlines, airports, navaids, approaches, holds, routes
    js/engine.js              browser live engine: phases, holds, landings, go-arounds, per-airport attribution
    js/store.js               static store: bundled snapshot + live updates kept in localStorage
    js/explore.js             search, airport panel, approach chart / navaids / routes dialog
    js/ref.js                 airline ICAO codes and aircraft type designators
    data/world.json           Natural Earth land, whole world plus South Asia detail
    data/india/               airports and runways, navaids, static snapshot
site/                         the built website that Vercel serves (hp export-site rewrites it)
api/live.js                   Vercel Function behind "Connect live": focus area or one India sweep tile per call
scripts/vercel-build.mjs      Vercel build step; vercel.json and .vercelignore configure the project
scripts/make_india_data.py    builds the world and India reference layers from OurAirports and Natural Earth
scripts/update-static.mjs     records the India sweep and merges it into the static snapshot
  bus/                        Redpanda/Kafka and in-memory buses
grafana/                      provisioned ClickHouse datasource + live dashboard
tests/                        41 tests on synthetic trajectories, parsers, KPIs, both pipelines and the website
```

## Testing

```bash
pytest -q
```

The suite flies synthetic aircraft through racetrack holds, orbits, S-turns, trombones, straight-in approaches,
go-arounds and departures, checks runway assignment for each runway, the trace and API parsers, the METAR decoder,
the ASMA references, DuckDB round trips, and the stream processor end to end (live hold flag, closure, airport state).
The website tests check the replay encoding against a Python twin of the browser decoder, run a recorded day
through the live hub, call every API endpoint and build the static site. With Node.js installed they also run the
Vercel function (filters, fallback, India tiles, focus points), the build script, and the browser engine on the
synthetic arrival, both for Chennai alone and with a list of airports (hold and landing attributed to the nearest
airport, snapshot and store merge), the METAR function, the browser forecast against Python on a trained model
(forecasts, SHAP contributions, reason sentences, METAR decoding, turnaround), and the browser engine forecasting
an arrival at 100 NM, scoring it when it lands and scoring its turnaround when it takes off again. The turnaround
tests fly synthetic aircraft through the real analysis (a 70 minute turnaround, a 7 hour stay, an aircraft that lands
twice before leaving, another airframe taking off in between) and check the pairing.
The ClickHouse DDL and every Grafana query were also run against an embedded ClickHouse engine (chDB).

## Data, licences and responsible use

* Flight data: [adsb.lol](https://adsb.lol) open data, **ODbL 1.0**. Credit adsb.lol, and publish any derived
  database under ODbL too. The live API is free and keyless; poll politely (default every 5 s).
* Airports, runways and navaids: [OurAirports](https://ourairports.com) (public domain). Coastlines: Natural Earth
  (public domain). The map draws coastlines only, no national borders.
* Approach charts in the site are schematics from runway coordinates and recorded tracks, **not for navigation**.
  Official charts are in the [AAI eAIP](https://aim-india.aai.aero/).
* Weather: aviationweather.gov (live) and the Iowa Environmental Mesonet archive (history).
* HoldingPattern reports commercial traffic only: airline-style callsigns, military aircraft excluded, nothing about
  private owners.
* Running your own receiver in India: customs has asked hobbyists for a WPC licence when importing receivers. Check the
  current WPC rules before putting up an antenna. The software works without any hardware.

## Limits

Coverage depends on volunteer receivers, so some flights are partial or missing (about 190 of Chennai's ~235 daily
arrivals were reconstructed), and coverage elsewhere in India is thinner still: the sweep sees whatever the volunteer
network sees. Because the India sweep revisits each area about every 45 seconds, holds away from the focused airport
are detected from sparser positions than Chennai's history (the engine tolerates 60-second gaps there), so short or
tight holds can be missed. Runway coordinates for a few small airports are missing in OurAirports and are rebuilt
from heading and length (marked `approx` in `airports.json`). Diversions are inferred from tracks, not airline data. Fuel numbers are model estimates.
The live stack is built and configured here, but its container images and live APIs could not be reached from the
build environment, so the live path was verified by replaying real days through the stream processor rather than
against the running services.
