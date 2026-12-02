"""Batch processing of backfilled days, with flights stitched across UTC midnight.

Each daily dump only holds that day's points, so a flight landing at 00:10 UTC has its
approach in one file and its landing in the next. Legs still open near the end of a day
are carried over and re-segmented together with the next day's points.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

import pandas as pd

from ..config import Config
from ..sources.history import load_trace_file, trace_to_frame
from .analyze import LegResult, analyze_leg, load_airports, results_to_frames
from .kpi import apply_asma, asma_reference, save_refs
from .tracks import is_excluded, leg_id, prepare, split_legs

log = logging.getLogger(__name__)


class HistoryProcessor:
    def __init__(self, cfg: Config, airports: pd.DataFrame | None = None, open_margin_s: float = 1800.0):
        self.cfg = cfg
        self.airports = airports
        self.open_margin_s = open_margin_s
        self.carry: dict[str, pd.DataFrame] = {}
        self.stats: dict[str, int] = {}

    def _analyze(self, raw: pd.DataFrame, day_end: float | None, next_carry: dict) -> list[LegResult]:
        results: list[LegResult] = []
        prepared = prepare(raw, self.cfg)
        for leg in split_legs(prepared, self.cfg):
            last = leg.iloc[-1]
            still_open = day_end is not None and last["ts"] >= day_end - self.open_margin_s and not bool(last["ground_like"])
            if still_open:
                next_carry[str(leg["icao"].iloc[0])] = leg
                continue
            reason = is_excluded(leg, self.cfg)
            self.stats[reason or "kept"] = self.stats.get(reason or "kept", 0) + 1
            if reason or leg["dist_nm"].min() > 100:
                continue
            try:
                results.append(analyze_leg(leg, self.cfg, self.airports, "history"))
            except Exception:  # noqa: BLE001
                log.exception("failed to analyse leg %s", leg_id(leg))
        return results

    def process_day(self, day_dir: str | Path) -> list[LegResult]:
        day_dir = Path(day_dir)
        day = dt.date.fromisoformat(day_dir.name)
        day_end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), tzinfo=dt.timezone.utc).timestamp()
        next_carry: dict[str, pd.DataFrame] = {}
        results: list[LegResult] = []
        for path in sorted(day_dir.glob("*.json.gz")):
            try:
                raw = trace_to_frame(load_trace_file(path))
            except Exception as exc:  # noqa: BLE001
                log.warning("skipping %s: %s", path, exc)
                continue
            if raw.empty:
                continue
            icao = str(raw["icao"].iloc[0])
            if icao in self.carry:
                raw = pd.concat([self.carry.pop(icao), raw], ignore_index=True)
            results += self._analyze(raw, day_end, next_carry)
        for icao, leg in self.carry.items():  # aircraft that did not reappear: their legs ended
            results += self._analyze(leg, None, next_carry)
        self.carry = next_carry
        log.info("%s: %d legs analysed, %d carried to next day", day, len(results), len(next_carry))
        return results

    def flush(self) -> list[LegResult]:
        results: list[LegResult] = []
        for leg in self.carry.values():
            results += self._analyze(leg, None, {})
        self.carry = {}
        return results


def refresh_asma(store, cfg: Config, refs_path: str | Path | None = None) -> dict:
    """Recompute unimpeded ASMA references over every stored arrival and update all flights."""
    flights = store.read("flights")
    if flights.empty:
        return {}
    refs = {int(r): asma_reference(flights, int(r)) for r in cfg["area"]["asma_rings_nm"]}
    updated = apply_asma(flights, refs)
    store.write("flights", updated)
    if refs_path:
        save_refs(refs, refs_path)
    return refs


def process_history(cfg: Config, store, raw_dir: str | Path, days: list[dt.date], ref_dir: str | Path = "data/ref") -> dict:
    proc = HistoryProcessor(cfg, load_airports(ref_dir))
    totals = {"flights": 0, "events": 0}
    pending: list[LegResult] = []
    for day in days:
        day_dir = Path(raw_dir) / f"{day:%Y-%m-%d}"
        if not day_dir.exists():
            log.warning("no raw data for %s (run `hp backfill` first)", day)
            continue
        pending += proc.process_day(day_dir)
        flights, events = results_to_frames(pending)
        totals["flights"] += store.write("flights", flights)
        totals["events"] += store.write("events", events)
        pending = []
    flights, events = results_to_frames(proc.flush())
    totals["flights"] += store.write("flights", flights)
    totals["events"] += store.write("events", events)
    refresh_asma(store, cfg, Path(cfg["model"]["dir"]) / "asma_reference.json")
    totals.update(proc.stats)
    return totals
