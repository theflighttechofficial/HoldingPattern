"""Additional ASMA time: the EUROCONTROL-style arrival delay KPI.

For each arrival, transit time = landing time - time of entering the ring (40 or 100 NM).
The unimpeded reference is a low percentile (default P20) of transit times for flights that
share entry sector, landing runway and wake class; additional time = actual - unimpeded.
Groups with too few flights fall back to (sector, runway), then (sector), then all arrivals.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

LEVELS = [("sector", "runway", "wake"), ("sector", "runway"), ("sector",), ()]


def asma_reference(flights: pd.DataFrame, ring: int, q: float = 0.2, min_n: int = 8) -> dict:
    col = f"asma{ring}_s"
    df = flights[(flights["kind"] == "arrival") & flights[col].notna()].copy()
    df = df.rename(columns={f"asma{ring}_sector": "sector", "landing_runway": "runway"})
    ref: dict = {"ring_nm": ring, "q": q, "min_n": min_n, "levels": {}}
    for keys in LEVELS:
        name = "|".join(keys) or "all"
        table = {}
        if keys:
            for k, g in df.groupby(list(keys), dropna=True):
                if len(g) >= min_n:
                    k = k if isinstance(k, tuple) else (k,)
                    table["|".join(map(str, k))] = float(np.quantile(g[col], q))
        elif len(df):
            table["all"] = float(np.quantile(df[col], q))
        ref["levels"][name] = table
    return ref


def unimpeded_for(ref: dict, sector: str | None, runway: str | None, wake: str | None) -> float | None:
    values = {"sector": sector, "runway": runway, "wake": wake}
    for keys in LEVELS:
        name = "|".join(keys) or "all"
        key = "|".join(str(values[k]) for k in keys) if keys else "all"
        if keys and any(values[k] is None for k in keys):
            continue
        v = ref["levels"].get(name, {}).get(key)
        if v is not None:
            return v
    return None


def apply_asma(flights: pd.DataFrame, refs: dict[int, dict]) -> pd.DataFrame:
    out = flights.copy()
    for ring, ref in refs.items():
        unimp = [
            unimpeded_for(ref, s, r, w) if pd.notna(a) else None
            for s, r, w, a in zip(out[f"asma{ring}_sector"], out["landing_runway"], out["wake"], out[f"asma{ring}_s"])
        ]
        out[f"asma{ring}_unimpeded_s"] = pd.array(unimp, dtype="Float64").astype(float)
        out[f"asma{ring}_add_s"] = out[f"asma{ring}_s"] - out[f"asma{ring}_unimpeded_s"]
    return out


def save_refs(refs: dict[int, dict], path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({str(k): v for k, v in refs.items()}, indent=2))


def load_refs(path: str | Path) -> dict[int, dict]:
    p = Path(path)
    if not p.exists():
        return {}
    return {int(k): v for k, v in json.loads(p.read_text()).items()}
