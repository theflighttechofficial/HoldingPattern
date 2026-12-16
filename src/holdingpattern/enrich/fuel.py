"""Fuel burn and CO2 for holding segments using OpenAP (TU Delft's open aircraft performance model).

Assumptions (documented in the README):
* aircraft mass = 90% of maximum landing weight (holding happens at the end of a flight);
* true airspeed from indicated airspeed when the trace has it (ISA conversion), else ground speed;
* CO2 = 3.16 kg per kg of jet fuel (ICAO emission index).
Types OpenAP does not model directly use its closest synonym and are flagged as such.
"""

from __future__ import annotations

import warnings
from functools import lru_cache

import numpy as np

CO2_PER_KG_FUEL = 3.16
MASS_FRACTION_OF_MLW = 0.90


@lru_cache(maxsize=256)
def _model(typecode: str):
    try:
        from openap import FuelFlow, prop
    except ImportError:  # optional dependency
        return None
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            ac = prop.aircraft(typecode.lower(), use_synonym=True)
            ff = FuelFlow(typecode.lower(), use_synonym=True)
        except Exception:  # noqa: BLE001 - unknown type, no synonym
            return None
    synonym = any("synonym" in str(w.message) for w in caught)
    mlw = ac.get("mlw") or ac.get("limits", {}).get("MLW") or 0.8 * float(ac["mtow"])
    return ff, float(mlw), synonym, str(ac.get("aircraft", typecode))


def _tas_kt(ias_kt: np.ndarray | None, gs_kt: np.ndarray, alt_ft: np.ndarray) -> np.ndarray:
    gs = np.asarray(gs_kt, dtype=float)
    if ias_kt is None:
        return gs
    ias = np.asarray(ias_kt, dtype=float)
    try:
        from openap import aero

        tas = aero.cas2tas(ias * aero.kts, np.nan_to_num(alt_ft) * aero.ft) / aero.kts
    except Exception:  # noqa: BLE001
        return gs
    return np.where(np.isnan(tas), gs, tas)


HOLD_ALT_FT = 10_000.0   # a typical holding level at Chennai (the holds seen run from ~5,000 to 15,000 ft)
HOLD_IAS_KT = 220.0      # below ICAO's 230 kt holding speed limit up to FL140


@lru_cache(maxsize=512)
def holding_fuel_flow_kg_min(typecode: str | None, alt_ft: float = HOLD_ALT_FT, ias_kt: float = HOLD_IAS_KT) -> float | None:
    """OpenAP fuel flow in level holding flight (kg per minute), at 90% of maximum landing weight.

    None when OpenAP is not installed or does not know the type.
    """
    if not typecode or not isinstance(typecode, str):
        return None
    model = _model(typecode.upper())
    if model is None:
        return None
    ff, mlw, _, _ = model
    tas = float(_tas_kt(np.array([ias_kt]), np.array([ias_kt]), np.array([alt_ft]))[0])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        flow = float(np.asarray(ff.enroute(mass=MASS_FRACTION_OF_MLW * mlw, tas=tas, alt=alt_ft, vs=0)).ravel()[0])
    return round(flow * 60.0, 2) if np.isfinite(flow) and flow > 0 else None


def segment_fuel(typecode: str | None, samples: dict) -> dict | None:
    """Integrate fuel flow over resampled samples (keys: ts, alt_ft, gs, optional ias, vrate)."""
    if not typecode or not isinstance(typecode, str):
        return None
    model = _model(typecode.upper())
    if model is None:
        return None
    ff, mlw, synonym, name = model
    ts = np.asarray(samples["ts"], dtype=float)
    if ts.size < 2:
        return None
    alt = np.nan_to_num(np.asarray(samples["alt_ft"], dtype=float), nan=5000.0)
    tas = _tas_kt(samples.get("ias"), samples["gs"], alt)
    tas = np.nan_to_num(tas, nan=220.0)
    vs = np.nan_to_num(np.asarray(samples.get("vrate", np.zeros_like(ts)), dtype=float))
    mass = MASS_FRACTION_OF_MLW * mlw
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        flow = np.asarray(ff.enroute(mass=np.full(ts.size, mass), tas=tas, alt=alt, vs=vs), dtype=float)
    flow = np.nan_to_num(flow, nan=0.0)
    fuel = float(np.trapezoid(flow, ts)) if hasattr(np, "trapezoid") else float(np.trapz(flow, ts))
    return {
        "fuel_kg": round(fuel, 1),
        "co2_kg": round(fuel * CO2_PER_KG_FUEL, 1),
        "fuel_model": name + (" (synonym)" if synonym else ""),
        "mass_kg": round(mass),
    }
