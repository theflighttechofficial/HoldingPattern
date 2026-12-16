"""Compact replays of recorded traffic for the website.

A replay is one JSON document per time window: a track per aircraft whose points
``[t, lat*1e4, lon*1e4, alt/10, track, gs, phase]`` (``t`` in seconds from the window start,
``alt`` -1 when unknown and 0 on the ground) are stored as one flat integer list ``d``.
The first point is absolute; after it ``t``, ``lat`` and ``lon`` are deltas from the
previous point (about a third smaller as JSON). The document also carries the holds, go-arounds,
diversions, landings, take-offs and (when a model exists) the predictions made at 100 NM.
Phases come from the analysed flights: 0 other, 1 arriving, 2 departing, 3 holding, 4 ground.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import Config
from ..geo import KM_PER_NM, haversine_km
from ..processing.analyze import airline_of
from ..sources.history import load_trace_file, trace_to_frame

log = logging.getLogger(__name__)

PHASES = {"other": 0, "arriving": 1, "departing": 2, "holding": 3, "ground": 4}
KIND_PHASE = {"arrival": 1, "diversion": 1, "departure": 2}


def _details(raw) -> dict:
    try:
        return json.loads(raw) if isinstance(raw, str) else {}
    except ValueError:
        return {}


def day_dirs(raw_dir: str | Path, start_ts: float, end_ts: float) -> list[Path]:
    d0 = dt.datetime.fromtimestamp(start_ts, dt.timezone.utc).date()
    d1 = dt.datetime.fromtimestamp(end_ts - 1e-6, dt.timezone.utc).date()
    out = []
    for i in range((d1 - d0).days + 1):
        p = Path(raw_dir) / f"{d0 + dt.timedelta(days=i):%Y-%m-%d}"
        if p.exists():
            out.append(p)
    return out


def available_days(raw_dir: str | Path) -> list[str]:
    return sorted(p.parent.name for p in Path(raw_dir).glob("*/_stats.json"))


@lru_cache(maxsize=3)
def _day_positions(day_dir: str, lat0: float, lon0: float, max_nm: float) -> pd.DataFrame:
    """All positions of one backfilled day within ``max_nm`` of the airport (cached)."""
    frames = []
    for path in sorted(Path(day_dir).glob("*.json.gz")):
        try:
            df = trace_to_frame(load_trace_file(path))
        except Exception as exc:  # noqa: BLE001
            log.warning("skipping %s: %s", path, exc)
            continue
        if df.empty:
            continue
        d = haversine_km(df["lat"].to_numpy(), df["lon"].to_numpy(), lat0, lon0) / KM_PER_NM
        df = df[d <= max_nm]
        if not df.empty:
            frames.append(df[["ts", "icao", "callsign", "typecode", "db_flags", "lat", "lon", "alt_baro", "on_ground",
                              "gs", "track", "vrate", "squawk", "category"]])
    if not frames:
        return pd.DataFrame(columns=["ts", "icao", "callsign", "typecode", "db_flags", "lat", "lon", "alt_baro",
                                     "on_ground", "gs", "track", "vrate", "squawk", "category"])
    out = pd.concat(frames, ignore_index=True)
    for col in ("icao", "callsign", "typecode", "squawk", "category"):
        out[col] = out[col].astype("category")
    return out.sort_values("ts", kind="stable").reset_index(drop=True)


def filter_positions(pos: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """Same commercial-traffic filter as the batch analysis (callsign pattern, no VIP, no military)."""
    if pos.empty:
        return pos
    f = cfg["filters"]
    cs = pos["callsign"].astype("string")
    keep = cs.str.match(f["callsign_regex"]).fillna(False).astype(bool)
    for prefix in f.get("exclude_callsign_prefixes", []):
        keep &= ~cs.str.startswith(prefix).fillna(False).astype(bool)
    if f.get("exclude_military", True):
        keep &= (pd.to_numeric(pos["db_flags"], errors="coerce").fillna(0).astype(int) & 1) == 0
    return pos[keep.to_numpy()]


def window_positions(raw_dir, start_ts: float, end_ts: float, cfg: Config, max_nm: float = 130.0) -> pd.DataFrame:
    ap = cfg.airport_obj
    parts = [_day_positions(str(p), ap.lat, ap.lon, max_nm) for p in day_dirs(raw_dir, start_ts, end_ts)]
    if not parts:
        return pd.DataFrame()
    pos = pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0]
    pos = pos[(pos["ts"] >= start_ts) & (pos["ts"] < end_ts)]
    return filter_positions(pos, cfg)


def _phases(pos: pd.DataFrame, flights: pd.DataFrame, holds: pd.DataFrame) -> np.ndarray:
    phase = np.zeros(len(pos), dtype=np.int8)
    ts = pos["ts"].to_numpy()
    icao = pos["icao"].to_numpy()
    if not flights.empty:
        for f in flights.itertuples():
            code = KIND_PHASE.get(f.kind)
            if code is None:
                continue
            m = (icao == f.icao) & (ts >= f.first_ts) & (ts <= f.last_ts)
            phase[m] = code
    for h in holds.itertuples():
        m = (icao == h.icao) & (ts >= h.start_ts) & (ts <= h.end_ts)
        phase[m] = PHASES["holding"]
    phase[pos["on_ground"].to_numpy(dtype=bool)] = PHASES["ground"]
    return phase


def build_replay(raw_dir, start_ts: float, end_ts: float, cfg: Config, flights: pd.DataFrame, events: pd.DataFrame,
                 step_s: float = 10.0, max_nm: float = 130.0, predictions: list[dict] | None = None,
                 meta: dict | None = None) -> dict:
    pos = window_positions(raw_dir, start_ts, end_ts, cfg, max_nm)
    fl = flights[(flights["last_ts"] >= start_ts) & (flights["first_ts"] <= end_ts)] if not flights.empty else flights
    ev = events[(events["start_ts"] < end_ts) & (events["end_ts"].fillna(events["start_ts"]) >= start_ts)] \
        if not events.empty else events
    holds = ev[ev["type"] == "hold"] if not ev.empty else ev
    tracks = []
    if not pos.empty:
        pos = pos.copy()
        pos["icao"] = pos["icao"].astype(str)
        pos = pos.sort_values(["icao", "ts"], kind="stable")
        pos["bucket"] = ((pos["ts"] - start_ts) // step_s).astype(int)
        pos = pos.drop_duplicates(["icao", "bucket"], keep="last").reset_index(drop=True)
        pos["phase"] = _phases(pos, fl, holds if not holds.empty else pd.DataFrame(columns=["icao", "start_ts", "end_ts"]))
        alt = pos["alt_baro"].to_numpy(dtype=float)
        alt10 = np.where(pos["on_ground"].to_numpy(dtype=bool), 0, np.where(np.isnan(alt), -1, np.round(alt / 10)))
        pts = np.column_stack([
            np.round(pos["ts"].to_numpy() - start_ts), np.round(pos["lat"].to_numpy() * 1e4),
            np.round(pos["lon"].to_numpy() * 1e4), alt10,
            np.nan_to_num(pos["track"].to_numpy(dtype=float), nan=-1).round(),
            np.nan_to_num(pos["gs"].to_numpy(dtype=float), nan=0).round(), pos["phase"].to_numpy(),
        ]).astype(np.int64)
        icaos = pos["icao"].astype(str)
        for icao, idx in icaos.groupby(icaos, sort=False).indices.items():
            cs = pos["callsign"].iloc[idx].dropna().astype(str)
            callsign = cs.mode().iloc[0] if not cs.empty else None
            tc = pos["typecode"].iloc[idx[0]]
            enc = pts[idx].copy()
            enc[1:, 0:3] = np.diff(pts[idx][:, 0:3], axis=0)
            tracks.append({"i": icao, "c": callsign, "t": tc if isinstance(tc, str) else None,
                           "a": airline_of(callsign), "d": enc.ravel().tolist()})
    events_out = []
    for r in ev.itertuples() if not ev.empty else []:
        d = _details(r.details)
        item = {"type": r.type, "c": r.callsign, "i": r.icao, "s": float(r.start_ts),
                "e": None if pd.isna(r.end_ts) else float(r.end_ts)}
        if r.type == "hold":
            item.update(laps=d.get("n_laps"), alt=None if pd.isna(r.alt_ft) else int(round(r.alt_ft, -2)),
                        dist=round(float(r.dist_nm), 1), min=round(r.duration_s / 60, 1), path=d.get("path", []),
                        fuel=None if pd.isna(r.fuel_kg) else round(float(r.fuel_kg)))
        elif r.type in ("go_around", "touch_and_go"):
            item.update(lat=r.lat, lon=r.lon, rw=r.runway)
        elif r.type == "suspected_diversion":
            item.update(to=d.get("diverted_to"), path=d.get("path", []))
        else:
            item.update(squawk=d.get("squawk"))
        events_out.append(item)
    landings = []
    takeoffs = []
    for f in fl.itertuples() if not fl.empty else []:
        if pd.notna(f.landing_ts) and start_ts <= f.landing_ts < end_ts:
            landings.append([float(f.landing_ts), f.landing_runway, f.callsign,
                             None if pd.isna(f.asma100_add_s) else round(f.asma100_add_s / 60, 1)])
        if pd.notna(f.takeoff_ts) and start_ts <= f.takeoff_ts < end_ts:
            takeoffs.append([float(f.takeoff_ts), f.takeoff_runway, f.callsign])
    return {
        "v": 2, "start": float(start_ts), "end": float(end_ts), "step": step_s, "tracks": tracks,
        "events": sorted(events_out, key=lambda e: e["s"]), "landings": sorted(landings), "takeoffs": sorted(takeoffs),
        "predictions": predictions or [], "meta": meta or {},
    }


def local_window(cfg: Config, start: str, end: str) -> tuple[float, float]:
    """'YYYY-MM-DDTHH:MM' local airport times -> epoch seconds."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(cfg["airport"]["timezone"])
    a = dt.datetime.fromisoformat(start).replace(tzinfo=tz).timestamp()
    b = dt.datetime.fromisoformat(end).replace(tzinfo=tz).timestamp()
    return a, b


def predictions_for_window(cfg: Config, flights: pd.DataFrame, events: pd.DataFrame, metar: pd.DataFrame | None,
                           model_dir: str | Path, start_ts: float, end_ts: float) -> list[dict]:
    """Predictions the model would have made at 100 NM for arrivals in the window (uses the train-split
    model in ``model_dir/eval`` when present so the demo shows out-of-sample predictions)."""
    from ..ml.features import build_training_frame
    from ..ml.predict import Predictor
    from ..ml.turnaround import pair_turnarounds

    path = Path(model_dir) / "eval" / "asma_model.joblib"
    if not path.exists():
        path = Path(model_dir) / "asma_model.joblib"
    if not path.exists() or flights.empty:
        return []
    pred = Predictor(path)
    # arrivals that diverted are forecast too, at their 100 NM crossing, as the live processor does
    data = build_training_frame(flights, events, metar if metar is not None and not metar.empty else None, cfg,
                                include_diversions=True)
    data = data[(data["asma100_entry_ts"] >= start_ts) & (data["asma100_entry_ts"] < end_ts)]
    if data.empty:
        return []
    fc = pred.predict_frame(data, typecodes=data["typecode"].tolist(), with_reasons=True)
    tf = pred.turnaround_frame(data, fc["p50"].to_numpy(), cfg["airport"]["timezone"])
    pairs = pair_turnarounds(flights).set_index("flight_id")["takeoff_ts"]

    def num(v, nd):
        return None if v is None or pd.isna(v) else round(float(v), nd)

    out = []
    for (_, row), (_, f) in zip(data.iterrows(), fc.iterrows()):
        out.append({"c": row["callsign"], "a": row["airline"], "t": row["typecode"] if isinstance(row["typecode"], str) else None,
                    "ts": float(row["asma100_entry_ts"]), "land": num(row["landing_ts"], 3), "pred": num(f["p50"], 1),
                    "prob": num(f["hold_prob"], 2), "lo": num(f["p10"], 1), "hi": num(f["p90"], 1),
                    "hm": num(f["exp_hold_min"], 1), "fuel": num(f["exp_fuel_kg"], 0), "co2": num(f["exp_co2_kg"], 0),
                    "why": [r["text"] for r in f["reasons"]],
                    "actual": None if pd.isna(row["asma100_add_min"]) else round(float(row["asma100_add_min"]), 1)})
        # next take-off from here: forecast, chance within 6 h, minutes on the ground, and what happened
        tr = tf.loc[row.name] if tf is not None else None
        out[-1] |= {"dep": num(tr["next_takeoff_ts"], 0) if tr is not None else None,
                    "dp": num(tr["depart_prob"], 2) if tr is not None else None,
                    "tm": num(tr["turn_min"], 0) if tr is not None else None,
                    "dep_act": num(pairs.get(row["flight_id"]), 0)}
        if row.get("kind") == "diversion":
            # no landing here: the diversion (and its time) instead of the actual extra minutes
            out[-1] |= {"div": row["diverted_to"] if isinstance(row["diverted_to"], str) else "?",
                        "held_min": num(row["hold_min"], 1),
                        "dep": None, "dp": None, "tm": None}
    return out


def safe_id(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")
