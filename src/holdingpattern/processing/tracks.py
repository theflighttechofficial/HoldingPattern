"""Turn raw positions into clean, airport-relative flight legs."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ..config import Airport, Config
from ..geo import FT_PER_M, KM_PER_NM, bearing_deg, haversine_km

STD_PRESSURE_HPA = 1013.25
FT_PER_HPA = 27.0  # pressure-altitude lapse near sea level


def prepare(df: pd.DataFrame, cfg: Config, qnh_hpa: float | pd.Series | None = None) -> pd.DataFrame:
    """Add altitude, height-above-airport and airport-relative geometry columns.

    ``alt_ft`` is an MSL estimate: barometric altitude corrected with QNH when known,
    otherwise GNSS altitude converted from the ellipsoid with the configured geoid height.
    """
    ap = cfg.airport_obj
    out = df.copy()
    for col in ("ts", "lat", "lon", "alt_baro", "alt_geom", "gs", "track", "vrate", "ias"):
        out[col] = pd.to_numeric(out[col], errors="coerce").astype(float)
    for col in ("on_ground", "stale", "new_leg"):
        out[col] = out[col].astype("boolean").fillna(False).astype(bool) if col in out else False
    out = out.sort_values("ts", kind="stable").reset_index(drop=True)
    baro = out["alt_baro"]
    if qnh_hpa is not None:
        baro = baro + (np.asarray(qnh_hpa, dtype=float) - STD_PRESSURE_HPA) * FT_PER_HPA
    geoid_ft = float(cfg["area"].get("geoid_undulation_m", 0.0)) * FT_PER_M
    geom_msl = out["alt_geom"].astype(float) - geoid_ft
    out["alt_ft"] = baro.where(baro.notna(), geom_msl)
    out.loc[out["on_ground"], "alt_ft"] = np.nan
    out["height_ft"] = (out["alt_ft"] - ap.elevation_ft).where(~out["on_ground"], 0.0)
    out["dist_km"] = haversine_km(out["lat"].to_numpy(), out["lon"].to_numpy(), ap.lat, ap.lon)
    out["dist_nm"] = out["dist_km"] / KM_PER_NM
    out["brg_from_apt"] = bearing_deg(ap.lat, ap.lon, out["lat"].to_numpy(), out["lon"].to_numpy())
    # Some transponders never report "on ground"; slow and low at the airport is treated as ground.
    slow_low = (out["gs"].fillna(999) < 50) & (out["height_ft"].fillna(9999) < 300) & (out["dist_km"] < 8)
    out["ground_like"] = out["on_ground"] | slow_low
    return out


def _fill_callsign(leg: pd.DataFrame) -> pd.DataFrame:
    cs = leg["callsign"].dropna()
    if not cs.empty:
        leg["callsign"] = cs.mode().iloc[0]
    return leg


def split_legs(df: pd.DataFrame, cfg: Config) -> list[pd.DataFrame]:
    """Split one aircraft's positions into flight legs.

    Boundaries: coverage gaps longer than ``segmentation.max_gap_s``, readsb's
    "new leg" flag, and a ground stop between a landing and the next take-off.
    """
    seg = cfg["segmentation"]
    if df.empty:
        return []
    df = df.sort_values("ts", kind="stable").reset_index(drop=True)
    ts = df["ts"].to_numpy()
    cut = np.zeros(len(df), dtype=bool)
    cut[1:] |= np.diff(ts) > float(seg["max_gap_s"])
    if "new_leg" in df:
        cut |= df["new_leg"].to_numpy(dtype=bool)
    cut[0] = False

    # landing followed by take-off inside one chunk: cut in the middle of the ground stop
    ground = (df["ground_like"] if "ground_like" in df else df["on_ground"]).to_numpy(dtype=bool)
    i, n = 0, len(df)
    while i < n:
        if ground[i] and i > 0 and not ground[i - 1]:
            j = i
            while j < n and ground[j]:
                j += 1
            if j < n and not cut[i:j + 1].any():
                cut[(i + j) // 2] = True
            i = j
        else:
            i += 1

    legs = []
    starts = np.flatnonzero(cut).tolist()
    bounds = [0] + starts + [n]
    for a, b in zip(bounds[:-1], bounds[1:]):
        leg = df.iloc[a:b]
        if len(leg) < int(seg["min_leg_points"]) or ground[a:b].all():
            continue
        legs.append(_fill_callsign(leg.reset_index(drop=True).copy()))
    return legs


def leg_id(leg: pd.DataFrame) -> str:
    return f"{leg['icao'].iloc[0]}-{int(leg['ts'].iloc[0])}"


def is_excluded(leg: pd.DataFrame, cfg: Config) -> str | None:
    """Return the reason a leg is filtered out, or None to keep it."""
    f = cfg["filters"]
    if f.get("exclude_military", True) and int(leg["db_flags"].iloc[0] or 0) & 1:
        return "military"
    callsign = leg["callsign"].iloc[0]
    if f.get("commercial_only", True):
        if not isinstance(callsign, str) or not re.match(f["callsign_regex"], callsign):
            return "non_commercial"
    if isinstance(callsign, str) and any(callsign.startswith(p) for p in f.get("exclude_callsign_prefixes", [])):
        return "excluded_prefix"
    return None


def resample(seg: pd.DataFrame, step_s: float) -> dict[str, np.ndarray]:
    """Resample a gap-free airborne segment to a fixed time step.

    Track uses the reported ground track where present, otherwise the bearing between
    consecutive fixes; it is unwrapped before interpolation so turns accumulate correctly.
    """
    t = seg["ts"].to_numpy(dtype=float)
    lat = seg["lat"].to_numpy(dtype=float)
    lon = seg["lon"].to_numpy(dtype=float)
    trk = seg["track"].to_numpy(dtype=float).copy()
    if len(t) >= 2:
        comp = np.empty_like(trk)
        comp[1:] = bearing_deg(lat[:-1], lon[:-1], lat[1:], lon[1:])
        comp[0] = comp[1]
        trk = np.where(np.isnan(trk), comp, trk)
    unwrapped = np.degrees(np.unwrap(np.radians(trk)))
    grid = np.arange(t[0], t[-1] + 1e-9, step_s)
    out = {"ts": grid}
    out["lat"] = np.interp(grid, t, lat)
    out["lon"] = np.interp(grid, t, lon)
    out["theta"] = np.interp(grid, t, unwrapped)
    for col in ("alt_ft", "gs", "ias", "vrate", "dist_km"):
        if col in seg:
            vals = seg[col].to_numpy(dtype=float)
            ok = ~np.isnan(vals)
            out[col] = np.interp(grid, t[ok], vals[ok]) if ok.sum() >= 2 else np.full(len(grid), np.nan)
    return out


def continuous_segments(leg: pd.DataFrame, mask: np.ndarray, max_gap_s: float) -> list[pd.DataFrame]:
    """Runs of rows where ``mask`` holds and consecutive fixes are at most ``max_gap_s`` apart."""
    rows = leg[mask]
    if rows.empty:
        return []
    t = rows["ts"].to_numpy()
    idx = rows.index.to_numpy()
    breaks = np.flatnonzero((np.diff(t) > max_gap_s) | (np.diff(idx) > 1)) + 1
    return [rows.iloc[a:b] for a, b in zip(np.r_[0, breaks], np.r_[breaks, len(rows)]) if b - a >= 3]
