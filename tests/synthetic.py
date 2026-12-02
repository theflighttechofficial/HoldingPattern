"""Synthetic trajectories for tests: fly a sequence of (duration, turn rate, speed, vertical speed) segments."""

from __future__ import annotations

import numpy as np
import pandas as pd

from holdingpattern.geo import destination
from holdingpattern.sources.history import TRACE_COLUMNS

T0 = 1_794_200_000.0  # 2026-11-09 UTC


def fly(lat, lon, alt_ft, track, segments, t0=T0, dt=4.0, icao="800abc", callsign="IGO123", typecode="A20N",
        squawk="1234", noise_m=0.0, seed=0, gs=250.0):
    rng = np.random.default_rng(seed)
    rows = []
    t = t0
    for seg in segments:
        n = int(round(seg["dur"] / dt))
        for _ in range(n):
            track = (track + seg.get("turn", 0.0) * dt) % 360.0
            speed = seg.get("gs", gs)
            lat, lon = destination(lat, lon, track, speed * 1.852 * dt / 3600.0)
            lat, lon = float(lat), float(lon)
            alt_ft = alt_ft + seg.get("vs", 0.0) * dt / 60.0
            ground = bool(seg.get("ground", False))
            jitter = rng.normal(0, noise_m / 111_000.0, 2) if noise_m else (0.0, 0.0)
            rows.append({
                "ts": t, "icao": icao, "registration": "VT-TST", "typecode": typecode, "db_flags": 0,
                "callsign": callsign, "squawk": seg.get("squawk", squawk), "emergency": "none", "category": "A3",
                "lat": lat + jitter[0], "lon": lon + jitter[1],
                "alt_baro": None if ground else round(alt_ft / 25) * 25, "alt_geom": None, "on_ground": ground,
                "gs": speed, "track": track, "vrate": seg.get("vs", 0.0), "ias": None, "source": "adsb_icao",
                "stale": False, "new_leg": False,
            })
            t += dt
    return pd.DataFrame(rows, columns=TRACE_COLUMNS), (lat, lon, alt_ft, track, t)


def racetrack(laps: int, leg_s: float = 60.0, turn_rate: float = 3.0):
    one = [{"dur": leg_s}, {"dur": 180.0 / turn_rate, "turn": turn_rate},
           {"dur": leg_s}, {"dur": 180.0 / turn_rate, "turn": turn_rate}]
    return one * laps


def final_approach(cfg, runway: str, start_nm: float = 10.0, gs: float = 140.0, dt: float = 4.0, **kw):
    """Straight-in approach on a runway's extended centreline, touchdown, then a ground roll."""
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == runway)
    hdg = float(rw["heading_true"])
    lat0, lon0 = destination(rw["lat"], rw["lon"], (hdg + 180.0) % 360.0, start_nm * 1.852)
    seconds = start_nm / gs * 3600.0
    alt0 = 52 + start_nm * 318.0  # ~3 degree glide path
    vs = -(alt0 - 52) / seconds * 60.0
    segs = [{"dur": seconds, "gs": gs, "vs": vs}, {"dur": 40.0, "gs": 60.0, "ground": True}]
    return fly(float(lat0), float(lon0), alt0, hdg, segs, dt=dt, **kw)
