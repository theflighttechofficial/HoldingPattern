"""Features known at the moment an arrival enters the 100 NM ring.

The same definitions are computed two ways: from stored flights/events for training
(:func:`build_training_frame`) and from the stream processor's in-memory state for live
predictions (:func:`live_features`), so the model sees identical inputs in both modes.
"""

from __future__ import annotations

import math
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..enrich.metar import wind_components
from ..processing.analyze import SECTORS

FEATURES = [
    "hour_sin", "hour_cos", "dow",
    "airborne_100nm", "airborne_40nm", "inbound_100nm", "holding_now", "arrivals_60m", "departures_60m",
    "recent_add_min",
    "sector_idx", "wake_heavy", "runway_idx",
    "wind_kt", "gust_kt", "vis_m", "ceiling_ft", "has_ts", "has_rain", "has_obscuration", "crosswind_kt",
]
WEATHER_FEATURES = ["wind_kt", "gust_kt", "vis_m", "ceiling_ft", "has_ts", "has_rain", "has_obscuration", "crosswind_kt"]
CATEGORICAL = ["sector_idx", "runway_idx"]
SECTOR_INDEX = {s: i for i, s in enumerate(SECTORS)}


def runway_index(cfg) -> dict[str, int]:
    return {r["ident"]: i for i, r in enumerate(cfg["airport"]["runways"])}


def runway_heading(cfg, ident: str | None) -> float | None:
    for r in cfg["airport"]["runways"]:
        if r["ident"] == ident:
            return float(r["heading_true"])
    return None


def time_features(ts: float, tz: str) -> dict:
    local = pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(ZoneInfo(tz))
    hour = local.hour + local.minute / 60.0
    return {"hour_sin": math.sin(2 * math.pi * hour / 24), "hour_cos": math.cos(2 * math.pi * hour / 24),
            "dow": float(local.weekday())}


def weather_features(metar_row: dict | None, runway_hdg: float | None) -> dict:
    keys = ["wind_kt", "gust_kt", "vis_m", "ceiling_ft", "has_ts", "has_rain", "has_obscuration"]
    if not metar_row:
        return {k: np.nan for k in keys} | {"crosswind_kt": np.nan}
    out = {}
    for k in keys:
        v = metar_row.get(k)
        out[k] = np.nan if v is None or pd.isna(v) else float(v)
    _, cross = wind_components(metar_row.get("wind_dir"), metar_row.get("wind_kt"), runway_hdg)
    out["crosswind_kt"] = np.nan if cross is None else cross
    return out


def _active(t: np.ndarray, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
    ok = ~(np.isnan(starts) | np.isnan(ends))
    s, e = np.sort(starts[ok]), np.sort(ends[ok])
    return np.searchsorted(s, t, "right") - np.searchsorted(e, t, "left")


def _count_in_window(t: np.ndarray, times: np.ndarray, window: float) -> np.ndarray:
    times = np.sort(times[~np.isnan(times)])
    return np.searchsorted(times, t, "left") - np.searchsorted(times, t - window, "left")


METAR_MAX_AGE_S = 3 * 3600.0  # a METAR older than this at prediction time counts as missing


class MetarAt:
    """The METAR in force at a time: the latest report at or before it, no older than METAR_MAX_AGE_S.

    Training, ``hp replay``, ``hp serve`` and the live processor all use this one rule, so the
    model sees weather the same way in every mode.
    """

    def __init__(self, metar: pd.DataFrame | None, max_age_s: float = METAR_MAX_AGE_S):
        m = metar.sort_values("ts").reset_index(drop=True) if metar is not None and not metar.empty else None
        self.ts = np.empty(0) if m is None else m["ts"].to_numpy(float)
        self.rows = [] if m is None else m.to_dict("records")
        self.max_age_s = max_age_s

    def __len__(self) -> int:
        return len(self.rows)

    def __call__(self, ts: float) -> dict | None:
        p = int(np.searchsorted(self.ts, ts, "right")) - 1
        return self.rows[p] if p >= 0 and ts - self.ts[p] <= self.max_age_s else None


RECENT_WINDOW_S = 2700.0  # "how delayed were the arrivals that just landed": last 45 minutes


def _recent_median(t: np.ndarray, land_ts: np.ndarray, values: np.ndarray, window: float = RECENT_WINDOW_S) -> np.ndarray:
    ok = ~(np.isnan(land_ts) | np.isnan(values))
    order = np.argsort(land_ts[ok])
    lt, vals = land_ts[ok][order], values[ok][order]
    lo = np.searchsorted(lt, t - window, "left")
    hi = np.searchsorted(lt, t, "left")
    return np.array([np.median(vals[a:b]) if b > a else np.nan for a, b in zip(lo, hi)])


def build_training_frame(flights: pd.DataFrame, events: pd.DataFrame, metar: pd.DataFrame | None, cfg,
                         include_diversions: bool = False) -> pd.DataFrame:
    """Model inputs for every arrival at its 100 NM crossing (and the targets).

    ``include_diversions``: also arrivals that crossed 100 NM inbound and then diverted (forecast at that crossing,
    as the live processor does, with no target and an unknown entry sector). Replays use this; training does not.
    """
    tz = cfg["airport"]["timezone"]
    arr = flights[(flights["kind"] == "arrival") & flights["asma100_entry_ts"].notna() & flights["landing_ts"].notna()]
    if include_diversions and "t_in100" in flights:
        div = flights[(flights["kind"] == "diversion") & flights["t_in100"].notna()]
        arr = pd.concat([arr, div.assign(asma100_entry_ts=div["t_in100"])], ignore_index=True)
    arr = arr.sort_values("asma100_entry_ts").reset_index(drop=True)
    t = arr["asma100_entry_ts"].to_numpy(float)
    f = flights

    def own(start_col, end_col):
        s, e = arr[start_col].to_numpy(float), arr[end_col].to_numpy(float)
        return ((s <= t) & (t <= e)).astype(int)

    feats = pd.DataFrame(index=arr.index)
    feats["airborne_100nm"] = _active(t, f["t_in100"].to_numpy(float), f["t_out100"].to_numpy(float)) - own("t_in100", "t_out100")
    feats["airborne_40nm"] = _active(t, f["t_in40"].to_numpy(float), f["t_out40"].to_numpy(float)) - own("t_in40", "t_out40")
    a = f[f["kind"] == "arrival"]
    feats["inbound_100nm"] = _active(t, a["asma100_entry_ts"].to_numpy(float), a["landing_ts"].to_numpy(float)) - own("asma100_entry_ts", "landing_ts")
    holds = events[events["type"] == "hold"] if not events.empty else events
    feats["holding_now"] = _active(t, holds["start_ts"].to_numpy(float), holds["end_ts"].to_numpy(float)) if len(holds) else 0
    feats["arrivals_60m"] = _count_in_window(t, f["landing_ts"].to_numpy(float), 3600.0)
    feats["recent_add_min"] = _recent_median(t, a["landing_ts"].to_numpy(float), a["asma100_add_s"].to_numpy(float) / 60.0)
    feats["departures_60m"] = _count_in_window(t, f["takeoff_ts"].to_numpy(float), 3600.0)

    tf = pd.DataFrame([time_features(x, tz) for x in t], index=arr.index)
    feats = pd.concat([feats, tf], axis=1)
    feats["sector_idx"] = arr["asma100_sector"].map(SECTOR_INDEX).astype(float)
    feats["wake_heavy"] = (arr["wake"] == "H").astype(float)

    # active runway = runway of the most recent landing before t
    landings = f[f["landing_ts"].notna() & f["landing_runway"].notna()].sort_values("landing_ts")
    rw_idx = runway_index(cfg)
    lt = landings["landing_ts"].to_numpy(float)
    pos = np.searchsorted(lt, t, "left") - 1
    active_rw = [landings["landing_runway"].iloc[p] if p >= 0 else None for p in pos]
    feats["runway_idx"] = [float(rw_idx[r]) if r in rw_idx else np.nan for r in active_rw]

    metar_at = MetarAt(metar)
    wx_rows = [weather_features(metar_at(tk), runway_heading(cfg, rw)) for tk, rw in zip(t, active_rw)]
    feats = pd.concat([feats, pd.DataFrame(wx_rows, index=arr.index)], axis=1)

    out = pd.concat([arr[["flight_id", "callsign", "airline", "asma100_entry_ts", "landing_ts", "landing_runway"]], feats], axis=1)
    out["asma100_add_min"] = arr["asma100_add_s"] / 60.0
    out["asma100_min"] = arr["asma100_s"] / 60.0
    out["hold_min"] = arr["hold_s"].fillna(0) / 60.0
    # not model inputs: the aircraft type and measured holding fuel, for the expected-fuel forecast
    out["typecode"] = arr["typecode"] if "typecode" in arr else None
    out["hold_fuel_kg"] = arr["hold_fuel_kg"] if "hold_fuel_kg" in arr else np.nan
    out["held"] = (arr["hold_s"].fillna(0) > 0).astype(int)
    if include_diversions:
        out["diverted_to"] = arr["diverted_to"] if "diverted_to" in arr else None
        out["kind"] = arr["kind"]
    return out


def live_features(snapshot: dict, entry_ts: float, sector: str | None, wake: str | None,
                  metar_row: dict | None, cfg) -> dict:
    rw = snapshot.get("arr_runway")
    feats = {k: float(snapshot.get(k, 0)) for k in
             ("airborne_100nm", "airborne_40nm", "inbound_100nm", "holding_now", "arrivals_60m", "departures_60m")}
    recent = snapshot.get("recent_add_min")
    feats["recent_add_min"] = np.nan if recent is None else float(recent)
    feats.update(time_features(entry_ts, cfg["airport"]["timezone"]))
    feats["sector_idx"] = float(SECTOR_INDEX[sector]) if sector in SECTOR_INDEX else np.nan
    feats["wake_heavy"] = 1.0 if wake == "H" else 0.0
    idx = runway_index(cfg)
    feats["runway_idx"] = float(idx[rw]) if rw in idx else np.nan
    feats.update(weather_features(metar_row, runway_heading(cfg, rw)))
    return feats
