"""Historical data for the website: insights, model, replays of recorded windows and days.

Everything here is computed from the DuckDB store, the raw backfill and the trained model,
cached in memory (keyed on the store's modification time) and, for replays, on disk.
The same functions feed the API server and the static export.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..config import Config
from .replays import available_days, build_replay, local_window, predictions_for_window

log = logging.getLogger(__name__)

ATTRIBUTION = ("ADS-B data: adsb.lol contributors, Open Database License (ODbL) 1.0. "
               "Coastline: Natural Earth (public domain). Airports: OurAirports (public domain).")


def jsonable(v):
    """Recursively convert numpy/pandas values, NaN and markup to plain JSON types."""
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if v is None or isinstance(v, (int, str, bool)):
        return v
    if isinstance(v, (pd.Timestamp, dt.datetime, dt.date)):
        return v.isoformat()
    if hasattr(v, "__html__"):
        return str(v)
    return str(v)


class HistoryData:
    def __init__(self, cfg: Config, db_path: str | Path | None = None, raw_dir: str | Path | None = None,
                 model_dir: str | Path | None = None, cache_dir: str | Path = "build/web-cache"):
        self.cfg = cfg
        self.db_path = Path(db_path or cfg["duckdb"]["path"])
        self.raw_dir = Path(raw_dir or cfg["history"]["raw_dir"])
        self.model_dir = Path(model_dir or cfg["model"]["dir"])
        self.cache_dir = Path(cache_dir)
        self.tz = ZoneInfo(cfg["airport"]["timezone"])
        self.web = cfg.get("web", {})
        self._lock = threading.RLock()
        self._mtime = None
        self._frames: dict[str, pd.DataFrame] = {}
        self._memo: dict[str, object] = {}

    # ------------------------------------------------------------------ store
    def _refresh(self) -> None:
        mtime = self.db_path.stat().st_mtime if self.db_path.exists() else None
        if mtime == self._mtime and self._frames:
            return
        from ..storage.duck import DuckDBStore

        frames = {}
        if self.db_path.exists():
            store = DuckDBStore(self.db_path, read_only=True)
            try:
                for table in ("flights", "events", "metar"):
                    try:
                        frames[table] = store.read(table)
                    except Exception:  # noqa: BLE001 - optional tables
                        frames[table] = pd.DataFrame()
            finally:
                store.con.close()
        self._frames = frames
        self._mtime = mtime
        self._memo.clear()

    def frames(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        with self._lock:
            self._refresh()
            return (self._frames.get("flights", pd.DataFrame()), self._frames.get("events", pd.DataFrame()),
                    self._frames.get("metar", pd.DataFrame()))

    def _cached(self, key: str, fn):
        with self._lock:
            self._refresh()
            if key not in self._memo:
                self._memo[key] = fn()
            return self._memo[key]

    def _store_view(self):
        flights, events, _ = self.frames()

        class _View:  # read-only adapter so report_context can reuse the loaded frames
            def read(self, table, where="", params=None):
                return {"flights": flights, "events": events}[table].copy()

        return _View()

    # ------------------------------------------------------------------ period helpers
    def local_day(self, ts: float) -> dt.date:
        return dt.datetime.fromtimestamp(ts, self.tz).date()

    def data_days(self) -> list[str]:
        """Local days that have analysed flights."""
        flights, _, _ = self.frames()
        if flights.empty:
            return []
        ref = flights["landing_ts"].fillna(flights["takeoff_ts"]).dropna()
        days = sorted({f"{self.local_day(t):%Y-%m-%d}" for t in ref})
        raw = set(available_days(self.raw_dir))
        return [d for d in days if d in raw] if raw else days

    def summary_period(self) -> tuple[str, str]:
        days = self.data_days()
        if not days:
            today = dt.date.today()
            return f"{today:%Y-%m-%d}", f"{today:%Y-%m-%d}"
        n = int(self.web.get("summary_days", 30))
        end = dt.date.fromisoformat(days[-1])
        start = max(dt.date.fromisoformat(days[0]), end - dt.timedelta(days=n - 1))
        return f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}"

    # ------------------------------------------------------------------ API views
    def meta(self) -> dict:
        ap = self.cfg.airport_obj
        rws = self.cfg["airport"]["runways"]
        pairs, seen = [], set()
        for r in rws:
            opp = next((o for o in rws if str(o["ident"]) == str(r.get("opposite"))), None)
            key = tuple(sorted([str(r["ident"]), str(r.get("opposite"))]))
            if opp is None or key in seen:
                continue
            seen.add(key)
            pairs.append({"name": f"{r['ident']}/{opp['ident']}", "a": [r["lat"], r["lon"]], "b": [opp["lat"], opp["lon"]]})
        featured = []
        for f in self.web.get("featured", []):
            a, b = local_window(self.cfg, f["start"], f["end"])
            featured.append({"id": f["id"], "title": f["title"], "blurb": f.get("blurb", ""), "focus": f.get("focus"),
                             "start": a, "end": b, "date": f["start"][:10]})
        flights, events, _ = self.frames()
        days = []
        for d in self.data_days():
            a, b = local_window(self.cfg, f"{d}T00:00", f"{(dt.date.fromisoformat(d) + dt.timedelta(days=1)):%Y-%m-%d}T00:00")
            fl = flights[(flights["landing_ts"].between(a, b - 1e-6))]
            ev = events[events["start_ts"].between(a, b - 1e-6)] if not events.empty else events
            holds = ev[ev["type"] == "hold"] if not ev.empty else ev
            days.append({"date": d, "arrivals": int(len(fl)), "holds": int(len(holds)),
                         "hold_min": round(float(holds["duration_s"].sum()) / 60, 1) if len(holds) else 0.0,
                         "go_arounds": int((ev["type"] == "go_around").sum()) if not ev.empty else 0,
                         "diversions": int((ev["type"] == "suspected_diversion").sum()) if not ev.empty else 0})
        judge = None
        j = self.web.get("judge")
        if j and any(f["id"] == j.get("replay") for f in featured):
            start, jump = local_window(self.cfg, j["start"], j["jump_at"])
            judge = {"replay": j["replay"], "start": start, "jump_at": jump, "speed": float(j.get("speed", 30)),
                     "focus": j.get("focus"), "weather": j.get("weather", "")}
        metrics = self._metrics()
        return jsonable({
            "airport": {"icao": ap.icao, "iata": ap.iata, "name": ap.name, "lat": ap.lat, "lon": ap.lon,
                        "elevation_ft": ap.elevation_ft, "timezone": self.cfg["airport"]["timezone"]},
            "runways": pairs, "rings_nm": [40, 100], "featured": featured, "days": days, "judge": judge,
            "summary_period": self.summary_period(), "attribution": ATTRIBUTION,
            "repo_url": self.web.get("repo_url") or None,
            "model": None if not metrics else {"version": metrics.get("trained_at"),
                                                "train_period": metrics.get("train_period"),
                                                "test_period": metrics.get("test_period")},
        })

    def _metrics(self) -> dict | None:
        path = self.model_dir / "metrics.json"
        return json.loads(path.read_text()) if path.exists() else None

    def summary(self) -> dict:
        def build():
            from ..report.build import report_context

            start, end = self.summary_period()
            metrics = self.model_dir / "metrics.json"
            ctx = report_context(self._store_view(), self.cfg, start, end,
                                 metrics_path=metrics if metrics.exists() else None)
            keep = ["period", "period_short", "generated", "k", "tables", "chart_map", "chart_map_mobile",
                    "chart_hold_daily", "chart_add_daily", "chart_hour", "chart_airlines", "worst_hour", "n_flights",
                    "map_data"]
            out = {k: ctx[k] for k in keep}
            out["start"], out["end"] = start, end
            out["turnaround"] = self._turnaround(start, end)
            return jsonable(out)

        return self._cached("summary", build)

    def _turnaround(self, start: str, end: str) -> dict | None:
        """Turnaround at the airport for landings in the summary period: pairing rate and minutes on the
        ground per airline and aircraft type (ml/turnaround.py)."""
        from ..ml.turnaround import pair_turnarounds, pairing_summary

        flights, _, _ = self.frames()
        if flights.empty:
            return None
        pairs = pair_turnarounds(flights)
        day = pairs["landing_ts"].map(lambda t: f"{self.local_day(t):%Y-%m-%d}")
        pairs = pairs[(day >= start) & (day <= end)]
        return pairing_summary(pairs) if len(pairs) else None

    def model(self) -> dict:
        def build():
            from ..report.build import report_context

            m = self._metrics()
            if not m:
                return {"available": False}
            start, end = self.summary_period()
            ctx = report_context(self._store_view(), self.cfg, start, end, metrics_path=self.model_dir / "metrics.json")
            out = {"available": True, "metrics": m, "chart": (ctx.get("model") or {}).get("chart"),
                   "importance": (ctx.get("model") or {}).get("importance", [])}
            preds = self.model_dir / "test_predictions.csv"
            if preds.exists():
                df = pd.read_csv(preds)
                out["test_predictions"] = df.head(2000).to_dict("records")
            return jsonable(out)

        return self._cached("model", build)

    # ------------------------------------------------------------------ replays
    def _disk_cached(self, name: str, fn) -> dict:
        path = self.cache_dir / f"{name}.json"
        stamp = f"{self._mtime}"
        if path.exists():
            try:
                doc = json.loads(path.read_text())
                if doc.get("meta", {}).get("stamp") == stamp:
                    return doc
            except ValueError:
                pass
        doc = fn()
        doc.setdefault("meta", {})["stamp"] = stamp
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(jsonable(doc), separators=(",", ":")))
        return doc

    def featured(self, replay_id: str) -> dict | None:
        spec = next((f for f in self.web.get("featured", []) if f["id"] == replay_id), None)
        if spec is None:
            return None
        flights, events, metar = self.frames()
        a, b = local_window(self.cfg, spec["start"], spec["end"])

        def build():
            step = float(self.web.get("replay_step_s", 10))
            preds = predictions_for_window(self.cfg, flights, events, metar, self.model_dir, a, b)
            return build_replay(self.raw_dir, a, b, self.cfg, flights, events, step_s=step,
                                max_nm=float(self.web.get("max_dist_nm", 130)), predictions=preds,
                                meta={"id": spec["id"], "title": spec["title"], "blurb": spec.get("blurb"),
                                      "focus": spec.get("focus"), "kind": "featured"})

        return self._disk_cached(f"replays/{replay_id}", build)

    def window(self, start_ts: float, end_ts: float, step_s: float, kind: str = "window", name: str | None = None) -> dict:
        flights, events, metar = self.frames()

        def build():
            preds = predictions_for_window(self.cfg, flights, events, metar, self.model_dir, start_ts, end_ts)
            return build_replay(self.raw_dir, start_ts, end_ts, self.cfg, flights, events, step_s=step_s,
                                max_nm=float(self.web.get("max_dist_nm", 130)), predictions=preds,
                                meta={"kind": kind})

        if name is None:
            return jsonable(build())
        return self._disk_cached(name, build)

    def day(self, date: str, step_s: float | None = None) -> dict | None:
        try:
            d = dt.date.fromisoformat(date)
        except ValueError:
            return None
        if date not in self.data_days():
            return None
        step = float(step_s or self.web.get("day_step_s", 30))
        a, b = local_window(self.cfg, f"{d:%Y-%m-%d}T00:00", f"{d + dt.timedelta(days=1):%Y-%m-%d}T00:00")
        return self.window(a, b, step, kind="day", name=f"days/{date}-{int(step)}")

    def live_chunk(self, date: str, hour: int, step_s: float = 10.0) -> dict | None:
        """One hour of a recorded day (the static site's simulated live view loads these)."""
        d = dt.date.fromisoformat(date)
        a, _ = local_window(self.cfg, f"{d:%Y-%m-%d}T00:00", f"{d:%Y-%m-%d}T01:00")
        a += hour * 3600
        return self.window(a, a + 3600, step_s, kind="live", name=f"live/{date}/{hour:02d}")

    def flight(self, flight_id: str) -> dict | None:
        flights, events, _ = self.frames()
        fl = flights[flights["flight_id"] == flight_id]
        if fl.empty:
            return None
        ev = events[events["flight_id"] == flight_id] if not events.empty else events
        return jsonable({"flight": fl.iloc[0].to_dict(), "events": ev.to_dict("records")})
