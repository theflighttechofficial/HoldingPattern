"""Turn LightGBM SHAP contributions into the top reasons for one forecast, in plain words.

Each reason names the input's value and how many minutes it adds to (or takes off) the forecast
compared with a typical arrival, e.g. "11 arrivals already inbound: +3.2 min". The two time-of-day
inputs (hour sine and cosine) are one reason.
"""

from __future__ import annotations

import math

import numpy as np

from ..processing.analyze import SECTORS

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
SECTOR_NAMES = {"N": "north", "NE": "north-east", "E": "east", "SE": "south-east", "S": "south",
                "SW": "south-west", "W": "west", "NW": "north-west"}


def _missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def _n(v, one: str, many: str) -> str:
    k = int(round(v))
    return f"{k} {one if k == 1 else many}"


def _hhmm(sin_v, cos_v) -> str:
    hour = (math.atan2(sin_v, cos_v) / (2 * math.pi) * 24) % 24
    h, m = int(hour), int(round((hour % 1) * 60))
    if m == 60:
        h, m = (h + 1) % 24, 0
    return f"{h:02d}:{m:02d}"


def describe(feature: str, feats: dict, runways: list[str] | None = None) -> str:
    """Plain-words description of one input's value."""
    v = feats.get(feature)
    if feature == "time_of_day":
        s, c = feats.get("hour_sin"), feats.get("hour_cos")
        return "time of day" if _missing(s) or _missing(c) else f"time of day ({_hhmm(s, c)})"
    if _missing(v):
        return {"recent_add_min": "no recent landings to compare with", "runway_idx": "runway in use not known",
                "sector_idx": "entry direction not known"}.get(feature, f"{feature.replace('_', ' ')} not reported")
    texts = {
        "inbound_100nm": lambda: _n(v, "arrival", "arrivals") + " already inbound",
        "airborne_100nm": lambda: _n(v, "aircraft", "aircraft") + " airborne within 100 NM",
        "airborne_40nm": lambda: _n(v, "aircraft", "aircraft") + " within 40 NM",
        "holding_now": lambda: "nobody holding now" if v < 0.5 else _n(v, "aircraft", "aircraft") + " holding now",
        "arrivals_60m": lambda: _n(v, "landing", "landings") + " in the last hour",
        "departures_60m": lambda: _n(v, "take-off", "take-offs") + " in the last hour",
        "recent_add_min": lambda: f"recent arrivals took {v:+.1f} min extra",
        "dow": lambda: DAYS[int(v) % 7],
        "sector_idx": lambda: f"arriving from the {SECTOR_NAMES.get(SECTORS[int(v)], SECTORS[int(v)])}"
        if 0 <= int(v) < len(SECTORS) else "entry direction",
        "wake_heavy": lambda: "heavy aircraft" if v >= 0.5 else "medium or light aircraft",
        "runway_idx": lambda: f"runway {runways[int(v)]} in use" if runways and 0 <= int(v) < len(runways)
        else "runway in use",
        "wind_kt": lambda: f"wind {v:.0f} kt",
        "gust_kt": lambda: f"gusts {v:.0f} kt",
        "vis_m": lambda: "visibility 10 km or more" if v >= 9999 else f"visibility {v / 1000:.1f} km",
        "ceiling_ft": lambda: f"cloud base {v:,.0f} ft",
        "has_ts": lambda: "thunderstorm or towering cloud reported" if v >= 0.5 else "no thunderstorm",
        "has_rain": lambda: "rain reported" if v >= 0.5 else "no rain",
        "has_obscuration": lambda: "haze or mist" if v >= 0.5 else "clear air",
        "crosswind_kt": lambda: f"crosswind {v:.0f} kt",
    }
    fn = texts.get(feature)
    return fn() if fn else f"{feature.replace('_', ' ')} {v:g}"


def reasons(contrib: np.ndarray, features: list[str], feats: dict, top: int = 3,
            runways: list[str] | None = None) -> list[dict]:
    """Top ``top`` reasons from one row of contributions (features..., base value)."""
    vals = dict(zip(features, contrib[: len(features)]))
    groups: dict[str, float] = {}
    for f, c in vals.items():
        key = "time_of_day" if f in ("hour_sin", "hour_cos") else f
        groups[key] = groups.get(key, 0.0) + float(c)
    order = sorted(groups, key=lambda k: -abs(groups[k]))
    out = []
    for k in order[:top]:
        c = groups[k]
        out.append({"feature": k, "min": round(c, 2), "text": f"{describe(k, feats, runways)}: {c:+.1f} min"})
    return out
