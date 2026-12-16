"""Service runners wiring sources, bus, processor and store together."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pandas as pd

from .config import Config
from .ml.features import METAR_MAX_AGE_S, MetarAt
from .ml.predict import Predictor
from .processing.analyze import load_airports
from .processing.kpi import load_refs
from .processing.stream import StreamProcessor

log = logging.getLogger(__name__)


class LatestMetar:
    """Cached lookup of the newest METAR in the store (refreshed every few minutes).

    Called with the position time; a report older than METAR_MAX_AGE_S counts as missing,
    as in training.
    """

    def __init__(self, store, station: str, refresh_s: float = 300.0):
        self.store, self.station, self.refresh_s = store, station, refresh_s
        self._row: dict | None = None
        self._at = -1e18

    def __call__(self, ts: float | None = None) -> dict | None:
        if time.monotonic() - self._at > self.refresh_s:
            self._at = time.monotonic()
            try:
                df = self.store.read("metar", "WHERE station = '%s' ORDER BY ts DESC LIMIT 1" % self.station)
                self._row = None if df.empty else df.iloc[0].to_dict()
            except Exception as exc:  # noqa: BLE001 - weather is optional
                log.debug("metar lookup failed: %s", exc)
        if self._row is not None and ts is not None and ts - float(self._row["ts"]) > METAR_MAX_AGE_S:
            return None
        return self._row


def build_processor(cfg: Config, store, bus=None, store_positions: bool = True, metar_provider=None) -> StreamProcessor:
    model_dir = Path(cfg["model"]["dir"])
    predictor = Predictor.maybe_load(model_dir)
    if predictor:
        log.info("loaded model %s", predictor.version)
    return StreamProcessor(
        cfg, store, bus=bus, predictor=predictor, asma_refs=load_refs(model_dir / "asma_reference.json"),
        airports=load_airports("data/ref"), metar_provider=metar_provider or LatestMetar(store, cfg["metar"]["station"]),
        store_positions=store_positions,
    )


def run_ingest(cfg: Config, source: str, bus_kind: str = "kafka") -> None:
    from .sources.live import make_poller

    poller = make_poller(source, cfg)
    topic = cfg["kafka"]["positions_topic"]
    if bus_kind == "kafka":
        from .bus.kafka import KafkaBus, ensure_topics

        ensure_topics(cfg["kafka"]["bootstrap"], [topic, cfg["kafka"]["events_topic"]])
        bus = KafkaBus(cfg["kafka"]["bootstrap"])
    else:
        bus = None
    log.info("polling %s every %ss -> %s", poller.url, poller.poll_seconds, bus_kind)
    n, last_log = 0, time.monotonic()
    for batch in poller.stream():
        for p in batch:
            if bus is None:
                print(p)
            else:
                bus.publish(topic, p["icao"], p)
        n += len(batch)
        if time.monotonic() - last_log > 60:
            log.info("published %d positions in the last minute", n)
            n, last_log = 0, time.monotonic()


def run_processor(cfg: Config, store) -> None:
    from .bus.kafka import KafkaBus, ensure_topics

    k = cfg["kafka"]
    ensure_topics(k["bootstrap"], [k["positions_topic"], k["events_topic"]])
    bus = KafkaBus(k["bootstrap"], group_id=k["group_id"], topics=[k["positions_topic"]])
    proc = build_processor(cfg, store, bus)
    log.info("processor consuming %s", k["positions_topic"])
    last_log = time.monotonic()
    try:
        while True:
            batch = bus.poll_batch(max_messages=2000, timeout=1.0)
            if batch:
                proc.on_positions(batch)
            else:
                proc.tick(time.time())  # idle: let wall-clock time close stale flights
            if time.monotonic() - last_log > 60:
                log.info("counters %s", dict(proc.counters))
                last_log = time.monotonic()
    finally:
        proc.close_all()
        bus.close()


def run_local(cfg: Config, source: str, store) -> None:
    """Single process: poll a source and process in-line (no Kafka). Good for a laptop or a Pi."""
    from .sources.live import make_poller

    poller = make_poller(source, cfg)
    proc = build_processor(cfg, store)
    log.info("local mode: %s -> %s", poller.url, getattr(store, "kind", "store"))
    try:
        for batch in poller.stream():
            if batch:
                proc.on_positions(batch)
            else:
                proc.tick(time.time())
    finally:
        proc.close_all()


def run_metar_live(cfg: Config, store) -> None:
    from .enrich.metar import fetch_awc

    m = cfg["metar"]
    while True:
        try:
            df = fetch_awc(m["station"], 3, m["awc_url"])
            store.write("metar", df)
            log.info("stored %d METARs (latest %s)", len(df), df["raw"].iloc[-1] if len(df) else "-")
        except Exception as exc:  # noqa: BLE001
            log.warning("METAR fetch failed: %s", exc)
        time.sleep(float(m["poll_seconds"]))


def replay_days(cfg: Config, raw_dir: str | Path, days, store, batch_s: float = 5.0, max_dist_nm: float = 160.0) -> dict:
    """Feed backfilled days through the live processor in event-time order (as if live)."""
    from .geo import KM_PER_NM, haversine_km
    from .sources.history import iter_day_frames

    ap = cfg.airport_obj
    # recorded days get the METAR in force at each position's time, not the newest one in the store
    try:
        metar = store.read("metar")
    except Exception:  # noqa: BLE001 - weather is optional
        metar = None
    proc = build_processor(cfg, store, metar_provider=MetarAt(metar))
    for day in days:
        frames = []
        for fr in iter_day_frames(Path(raw_dir) / f"{day:%Y-%m-%d}"):
            d = haversine_km(fr["lat"].to_numpy(), fr["lon"].to_numpy(), ap.lat, ap.lon) / KM_PER_NM
            frames.append(fr[d <= max_dist_nm])
        if not frames:
            continue
        pos = pd.concat(frames, ignore_index=True).sort_values("ts", kind="stable")
        pos = pos.astype(object).where(pos.notna(), None)
        buckets = (pos["ts"].astype(float) // batch_s).astype(int)
        for _, chunk in pos.groupby(buckets, sort=True):
            proc.on_positions(chunk.to_dict("records"))
        log.info("replayed %s: %s", day, dict(proc.counters))
    proc.close_all()
    return dict(proc.counters)
