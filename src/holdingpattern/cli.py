"""Command line entry point: ``hp <command>``.

Batch:   backfill, process-history, metar-history, train, report, replay
Live:    ingest (source -> Kafka), process (Kafka -> ClickHouse), metar-live, run-local (no Kafka)
Admin:   init-db, ddl
"""

from __future__ import annotations

import argparse
import os
import datetime as dt
import json
import logging
import sys
from pathlib import Path

from .config import load_config


def _dates(values: list[str]) -> list[dt.date]:
    out: list[dt.date] = []
    for v in values:
        if ".." in v:
            a, b = (dt.date.fromisoformat(x) for x in v.split(".."))
            out.extend(a + dt.timedelta(days=i) for i in range((b - a).days + 1))
        else:
            out.append(dt.date.fromisoformat(v))
    return out


def _store(args, cfg):
    from .storage import open_store

    if getattr(args, "db", None):
        cfg["duckdb"]["path"] = args.db
    return open_store(args.store, cfg)


# --------------------------------------------------------------------------- batch commands

def cmd_backfill(args, cfg) -> int:
    from .sources.history import backfill_day

    ap = cfg.airport_obj
    out_dir = Path(args.out or cfg["history"]["raw_dir"])
    instances = [args.instance] if args.instance else [cfg["history"]["instance"], "staging-0", "prod-1"]
    failed = []
    for day in _dates(args.date):
        if not args.force and (out_dir / f"{day:%Y-%m-%d}" / "_stats.json").exists():
            logging.info("%s already backfilled; skipping (use --force to redo)", day)
            continue
        for inst in dict.fromkeys(instances):
            try:
                backfill_day(
                    day, out_dir, ap.lat, ap.lon, float(cfg["area"]["capture_radius_km"]),
                    instance=inst, repo_template=cfg["history"]["repo_template"], workers=args.workers,
                )
                break
            except Exception as exc:  # noqa: BLE001 - try the next replica, keep going
                logging.warning("%s %s failed: %s", day, inst, exc)
        else:
            failed.append(str(day))
    if failed:
        logging.error("days not backfilled: %s", ", ".join(failed))
        return 1
    return 0


def cmd_process_history(args, cfg) -> int:
    from .processing.batch import process_history

    store = _store(args, cfg)
    totals = process_history(cfg, store, args.raw or cfg["history"]["raw_dir"], _dates(args.date))
    print(json.dumps(totals, indent=2))
    return 0


def cmd_replay(args, cfg) -> int:
    from .pipeline import replay_days

    store = _store(args, cfg)
    counters = replay_days(cfg, args.raw or cfg["history"]["raw_dir"], _dates(args.date), store)
    print(json.dumps(counters, indent=2))
    return 0


def cmd_metar_history(args, cfg) -> int:
    from .enrich.metar import fetch_iem

    store = _store(args, cfg)
    m = cfg["metar"]
    df = fetch_iem(m["station"], dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end), m["iem_url"])
    print(f"stored {store.write('metar', df)} METARs for {m['station']}")
    return 0


def cmd_train(args, cfg) -> int:
    from .ml.train import train
    from .processing.batch import refresh_asma

    store = _store(args, cfg)
    out = Path(args.out or cfg["model"]["dir"])
    # the model's target depends on the unimpeded references, so they ship together
    refresh_asma(store, cfg, out / "asma_reference.json")
    metrics = train(store, cfg, out)
    shown = ("n_train", "n_test", "weather_features", "metar_coverage", "baseline_median", "baseline_hour_of_day",
             "model", "mae_improvement_vs_best_baseline_pct")
    rolling = metrics.get("rolling", {})
    print(json.dumps({k: metrics[k] for k in shown} | {
        "rolling_summary": rolling.get("summary"), "rolling_weeks": rolling.get("weeks"),
        "ablation": rolling.get("ablation"), "by_weather": rolling.get("by_weather")}, indent=2))
    return 0


def cmd_export_model(args, cfg) -> int:
    from .ml.export import export_model

    res = export_model(args.model_dir or cfg["model"]["dir"], args.out, None if args.no_check else args.check, cfg)
    print(json.dumps(res, indent=2))
    return 0


def cmd_report(args, cfg) -> int:
    from .report.build import build_report

    store = _store(args, cfg)
    path = build_report(store, cfg, args.start, args.end, args.out, title=args.title,
                        metrics_path=Path(cfg["model"]["dir"]) / "metrics.json", spotlight=args.spotlight)
    print(f"report written to {path}")
    return 0


# --------------------------------------------------------------------------- live commands

def cmd_ingest(args, cfg) -> int:
    from .pipeline import run_ingest

    run_ingest(cfg, args.source, args.bus)
    return 0


def cmd_process(args, cfg) -> int:
    from .pipeline import run_processor

    run_processor(cfg, _store(args, cfg))
    return 0


def cmd_run_local(args, cfg) -> int:
    from .pipeline import run_local

    run_local(cfg, args.source, _store(args, cfg))
    return 0


def cmd_metar_live(args, cfg) -> int:
    from .pipeline import run_metar_live

    run_metar_live(cfg, _store(args, cfg))
    return 0


LIVE_CHOICES = ["replay", "adsblol", "airplaneslive", "readsb", "kafka", "off"]


def cmd_serve(args, cfg) -> int:
    import uvicorn

    from .processing.analyze import load_airports
    from .web.data import HistoryData
    from .web.hub import LiveHub, PollerSource, ReplaySource
    from .web.server import create_app

    w = cfg.get("web", {})
    live = args.live or str(w.get("live", "replay"))
    if live not in LIVE_CHOICES:
        raise SystemExit(f"unknown live source {live!r}; choose one of {', '.join(LIVE_CHOICES)}")
    from .enrich.metar import LiveMetarFeed
    from .ml.features import MetarAt

    data = HistoryData(cfg, raw_dir=args.raw, cache_dir=args.cache)
    m = cfg["metar"]
    # the model's weather inputs: recorded METARs for replays, aviationweather.gov for live feeds
    live_metar = LiveMetarFeed(m["station"], m["awc_url"], float(m["poll_seconds"]))
    hub = None
    if live == "replay":
        days = _dates(args.replay_days) if args.replay_days else [dt.date.fromisoformat(w.get("demo_day"))]
        src = ReplaySource(cfg, args.raw or cfg["history"]["raw_dir"], days, speed=args.speed,
                           align_clock=args.speed == 1.0)
        hub = LiveHub(cfg, src, airports=load_airports("data/ref"), metar_provider=MetarAt(data.frames()[2]))
    elif live == "kafka":
        from .bus.kafka import KafkaBus
        from .web.hub import BusSource

        k = cfg["kafka"]
        bus = KafkaBus(k["bootstrap"], group_id=f"{k['group_id']}-web", topics=[k["positions_topic"]])
        hub = LiveHub(cfg, BusSource(bus, cfg), airports=load_airports("data/ref"), metar_provider=live_metar)
    elif live in ("adsblol", "airplaneslive", "readsb"):
        from .sources.live import make_poller

        hub = LiveHub(cfg, PollerSource(make_poller(live, cfg), cfg), airports=load_airports("data/ref"),
                      metar_provider=live_metar)
    app = create_app(cfg, data, hub, cors_origins=args.cors)
    port = args.port or int(os.environ.get("PORT") or w.get("port", 8000))
    uvicorn.run(app, host=args.host or w.get("host", "0.0.0.0"), port=port, log_level="info", proxy_headers=True,
                forwarded_allow_ips="*")
    return 0


def cmd_export_site(args, cfg) -> int:
    from .web.data import HistoryData
    from .web.export import export_site

    data = HistoryData(cfg, raw_dir=args.raw, cache_dir=args.cache)
    days = [f"{d:%Y-%m-%d}" for d in _dates(args.days)] if args.days else None
    res = export_site(cfg, args.out, data, demo_day=args.demo_day, days=days, live_url=args.live_url, progress=print)
    print(f"wrote {res['out']} ({res['bytes'] / 1e6:.1f} MB)")
    return 0


def cmd_init_db(args, cfg) -> int:
    store = _store(args, cfg)
    print(f"{args.store} schema ready")
    store.close()
    return 0


def cmd_ddl(args, cfg) -> int:
    from .storage.clickhouse import ddl

    print(";\n\n".join(ddl(cfg["clickhouse"]["database"])) + ";")
    return 0


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hp", description="HoldingPattern: ADS-B analytics for Chennai airspace")
    p.add_argument("--config", help="path to YAML config (default config/maa.yaml)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    def store_args(sp, default="duckdb"):
        sp.add_argument("--store", choices=["duckdb", "clickhouse"], default=default)
        sp.add_argument("--db", help="DuckDB file (default duckdb.path)")

    b = sub.add_parser("backfill", help="stream adsb.lol history for UTC dates and keep traces near the airport")
    b.add_argument("--date", nargs="+", required=True, help="YYYY-MM-DD or YYYY-MM-DD..YYYY-MM-DD")
    b.add_argument("--out", help="raw trace directory (default history.raw_dir)")
    b.add_argument("--instance", help="readsb instance: prod-0, prod-1 or staging-0")
    b.add_argument("--workers", type=int, default=2)
    b.add_argument("--force", action="store_true", help="re-download days that already have data")
    b.set_defaults(func=cmd_backfill)

    ph = sub.add_parser("process-history", help="analyse backfilled days into flights and events")
    ph.add_argument("--date", nargs="+", required=True)
    ph.add_argument("--raw", help="raw trace directory")
    store_args(ph)
    ph.set_defaults(func=cmd_process_history)

    rp = sub.add_parser("replay", help="run backfilled days through the live stream processor")
    rp.add_argument("--date", nargs="+", required=True)
    rp.add_argument("--raw")
    store_args(rp)
    rp.set_defaults(func=cmd_replay)

    mh = sub.add_parser("metar-history", help="load historical METARs (Iowa Environmental Mesonet)")
    mh.add_argument("--start", required=True)
    mh.add_argument("--end", required=True)
    store_args(mh)
    mh.set_defaults(func=cmd_metar_history)

    tr = sub.add_parser("train", help="train the arrival-delay model (time-based split)")
    tr.add_argument("--out", help="model directory (default model.dir)")
    store_args(tr)
    tr.set_defaults(func=cmd_train)

    em = sub.add_parser("export-model", help="write the trained forecast as JSON trees for the browser")
    em.add_argument("--model-dir", help="trained model directory (default model.dir)")
    em.add_argument("--out", default="site/data/model-trees.json", help="browser model (default site/data/model-trees.json)")
    em.add_argument("--check", default="models/model-check.json",
                    help="Python forecasts for the test arrivals, for scripts/check-model.mjs (default models/model-check.json)")
    em.add_argument("--no-check", action="store_true", help="skip the check file")
    em.set_defaults(func=cmd_export_model)

    rpt = sub.add_parser("report", help="build the self-contained HTML 'Chennai Skies' report")
    rpt.add_argument("--start", required=True, help="first UTC date (YYYY-MM-DD)")
    rpt.add_argument("--end", required=True, help="last UTC date, inclusive")
    rpt.add_argument("--out", default="reports/chennai-skies.html")
    rpt.add_argument("--title", default="Chennai Skies")
    rpt.add_argument("--spotlight", help="optional 'YYYY-MM-DDTHH:MM/YYYY-MM-DDTHH:MM' local-time window to feature")
    store_args(rpt)
    rpt.set_defaults(func=cmd_report)

    ig = sub.add_parser("ingest", help="poll a live source and publish positions to Kafka")
    ig.add_argument("--source", choices=["adsblol", "airplaneslive", "readsb"], default="adsblol")
    ig.add_argument("--bus", choices=["kafka", "stdout"], default="kafka")
    ig.set_defaults(func=cmd_ingest)

    pr = sub.add_parser("process", help="consume positions from Kafka and run the stream processor")
    store_args(pr, default="clickhouse")
    pr.set_defaults(func=cmd_process)

    rl = sub.add_parser("run-local", help="poll + process in one process, no Kafka")
    rl.add_argument("--source", choices=["adsblol", "airplaneslive", "readsb"], default="adsblol")
    store_args(rl)
    rl.set_defaults(func=cmd_run_local)

    ml = sub.add_parser("metar-live", help="poll aviationweather.gov for the latest METARs")
    store_args(ml, default="clickhouse")
    ml.set_defaults(func=cmd_metar_live)

    sv = sub.add_parser("serve", help="run the website: live map (SSE), replays, insights and model views")
    sv.add_argument("--live", choices=LIVE_CHOICES, default=None,
                    help="live feed: a recorded day on the wall clock, an ADS-B API, the ingest topic, or none "
                         "(default: web.live, settable with HP_WEB__LIVE; replay if unset)")
    sv.add_argument("--replay-days", nargs="*", help="recorded days for --live replay (default: web.demo_day)")
    sv.add_argument("--speed", type=float, default=1.0, help="replay speed; 1 follows the wall clock")
    sv.add_argument("--raw", help="backfill directory (default: history.raw_dir)")
    sv.add_argument("--cache", default="build/web-cache", help="replay cache directory")
    sv.add_argument("--host")
    sv.add_argument("--port", type=int, help="default: $PORT, then web.port (8000)")
    sv.add_argument("--cors", nargs="*", help="origins allowed to read the API from a browser (default: web.cors_origins, *)")
    sv.set_defaults(func=cmd_serve)

    ex = sub.add_parser("export-site", help="write the website as static files (simulated live + replays)")
    ex.add_argument("--out", default="site", help="output folder (default ./site, which the repository commits for Vercel)")
    ex.add_argument("--days", nargs="*", help="recorded days with a day replay (default: all)")
    ex.add_argument("--demo-day", help="day played in step with the clock (default: web.demo_day)")
    ex.add_argument("--live-url", help="https URL of a running `hp serve`; the site shows its live feed and falls back "
                                       "to the simulated day when it is unreachable")
    ex.add_argument("--raw", help="backfill directory (default: history.raw_dir)")
    ex.add_argument("--cache", default="build/web-cache", help="replay cache directory")
    ex.set_defaults(func=cmd_export_site)

    idb = sub.add_parser("init-db", help="create tables")
    store_args(idb)
    idb.set_defaults(func=cmd_init_db)

    dd = sub.add_parser("ddl", help="print the ClickHouse DDL")
    dd.set_defaults(func=cmd_ddl)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config(args.config)
    return int(args.func(args, cfg) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
