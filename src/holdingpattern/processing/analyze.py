"""Per-leg analysis: classify the flight, run every detector, compute ASMA times and fuel."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import orjson
import pandas as pd

from ..config import Config
from ..enrich.fuel import segment_fuel
from .detect import (
    detect_emergencies,
    detect_go_arounds,
    detect_holds,
    detect_landing,
    detect_suspected_diversion,
    detect_takeoff,
    ring_dwell,
    ring_entry,
)
from .tracks import is_excluded, leg_id, prepare, split_legs

log = logging.getLogger(__name__)

AIRLINES = {
    "IGO": "IndiGo", "AIC": "Air India", "AXB": "Air India Express", "AKJ": "Akasa Air", "SEJ": "SpiceJet",
    "LLR": "Alliance Air", "UAE": "Emirates", "QTR": "Qatar Airways", "ETD": "Etihad", "SIA": "Singapore Airlines",
    "TGW": "Scoot", "MAS": "Malaysia Airlines", "AXM": "AirAsia", "ALK": "SriLankan", "THA": "Thai Airways",
    "DLH": "Lufthansa", "BAW": "British Airways", "AFR": "Air France", "ABY": "Air Arabia", "OMA": "Oman Air",
    "KAC": "Kuwait Airways", "GFA": "Gulf Air", "SVA": "Saudia", "FDB": "flydubai", "ETH": "Ethiopian",
    "CPA": "Cathay Pacific", "MXD": "Batik Air Malaysia", "BTK": "Batik Air", "VJC": "VietJet", "FDX": "FedEx",
    "UPS": "UPS", "BDA": "Blue Dart", "BBC": "Biman Bangladesh", "UBG": "US-Bangla", "RBA": "Royal Brunei",
    "CSN": "China Southern", "CSC": "Sichuan Airlines", "VJT": "VistaJet", "CES": "China Eastern", "KAL": "Korean Air", "JAL": "Japan Airlines",
}

HEAVY_TYPES = {
    "A306", "A310", "A332", "A333", "A338", "A339", "A342", "A343", "A345", "A346", "A359", "A35K", "A388",
    "B744", "B748", "B762", "B763", "B764", "B772", "B773", "B77L", "B77W", "B778", "B779", "B788", "B789",
    "B78X", "MD11", "IL76", "C17", "A400", "AN12", "AN124",
}

SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def sector(bearing: float | None) -> str | None:
    if bearing is None or np.isnan(bearing):
        return None
    return SECTORS[int(((bearing + 22.5) % 360) // 45)]


def wake_class(typecode: str | None, category: str | None) -> str:
    if typecode in HEAVY_TYPES or category == "A5":
        return "H"
    if category in {"A1", "A2"}:
        return "L"
    return "M"


def airline_of(callsign: str | None) -> str | None:
    if not isinstance(callsign, str) or len(callsign) < 3:
        return None
    return AIRLINES.get(callsign[:3], callsign[:3])


@dataclass
class LegResult:
    flight: dict
    events: list[dict] = field(default_factory=list)


def _event(fid: str, meta: dict, etype: str, start: float, end: float | None, **kw) -> dict:
    details = kw.pop("details", {})
    ev = {
        "event_id": f"{fid}:{etype}:{int(start)}", "flight_id": fid, "icao": meta["icao"],
        "callsign": meta["callsign"], "airline": meta["airline"], "typecode": meta["typecode"], "type": etype,
        "start_ts": start, "end_ts": end, "duration_s": None if end is None else end - start,
        "lat": None, "lon": None, "alt_ft": None, "dist_nm": None, "runway": None, "fuel_kg": None, "co2_kg": None,
    }
    ev.update(kw)
    ev["details"] = orjson.dumps(details, option=orjson.OPT_SERIALIZE_NUMPY).decode()
    return ev


def analyze_leg(leg: pd.DataFrame, cfg: Config, airports: pd.DataFrame | None = None, source: str = "history") -> LegResult:
    ap = cfg.airport_obj
    fid = leg_id(leg)
    callsign = leg["callsign"].iloc[0] if isinstance(leg["callsign"].iloc[0], str) else None
    typecode = leg["typecode"].iloc[0] if isinstance(leg["typecode"].iloc[0], str) else None
    category = leg["category"].dropna().iloc[0] if leg["category"].notna().any() else None
    meta = {"icao": leg["icao"].iloc[0], "callsign": callsign, "airline": airline_of(callsign), "typecode": typecode}

    landing = detect_landing(leg, ap, cfg)
    takeoff = detect_takeoff(leg, ap, cfg)
    if landing and takeoff:
        kind = "local" if takeoff.ts < landing.ts else "arrival"
        if kind == "arrival":
            takeoff = None
    elif landing:
        kind = "arrival"
    elif takeoff:
        kind = "departure"
    else:
        kind = "overflight" if leg["dist_nm"].min() <= 100 else "other"

    holds = detect_holds(leg, ap, cfg)
    go_arounds = detect_go_arounds(leg, ap, cfg)
    diversion = detect_suspected_diversion(leg, ap, cfg, landing, takeoff, airports, holds)
    if diversion:
        kind = "diversion"
    emergencies = detect_emergencies(leg)

    events: list[dict] = []
    hold_s = fuel_total = co2_total = 0.0
    fuel_known = False
    for h in holds:
        if landing and h.start_ts > landing.ts:
            continue
        fuel = segment_fuel(typecode, h.samples)
        details = h.to_details()
        if fuel:
            details.update(fuel)
            fuel_total += fuel["fuel_kg"]
            co2_total += fuel["co2_kg"]
            fuel_known = True
        hold_s += h.duration_s
        events.append(_event(
            fid, meta, "hold", h.start_ts, h.end_ts, lat=h.lat, lon=h.lon, alt_ft=h.alt_mean_ft, dist_nm=h.dist_nm,
            fuel_kg=fuel["fuel_kg"] if fuel else None, co2_kg=fuel["co2_kg"] if fuel else None, details=details,
        ))
    for g in go_arounds:
        events.append(_event(
            fid, meta, g.kind, g.ts, None, lat=g.lat, lon=g.lon, alt_ft=g.min_height_ft + ap.elevation_ft,
            runway=g.runway, details={"min_height_ft": g.min_height_ft, "climb_ft": g.climb_ft},
        ))
    if diversion:
        path = leg[leg["ts"] >= diversion.ts - 1800][["lat", "lon", "alt_ft"]].iloc[::6]
        events.append(_event(
            fid, meta, "suspected_diversion", diversion.ts, float(leg["ts"].iloc[-1]),
            lat=diversion.last_lat, lon=diversion.last_lon, alt_ft=diversion.last_alt_ft,
            details={"diverted_to": diversion.diverted_to, "reason": diversion.reason,
                     "path": [[round(a, 5), round(b, 5), None if pd.isna(c) else int(c)] for a, b, c in path.to_numpy()]},
        ))
    for e in emergencies:
        events.append(_event(fid, meta, "emergency_squawk", e.start_ts, e.end_ts,
                             details={"squawk": e.squawk, "emergency": e.emergency}))

    flight = {
        "flight_id": fid, "icao": meta["icao"], "callsign": callsign, "airline": meta["airline"],
        "registration": leg["registration"].iloc[0], "typecode": typecode, "wake": wake_class(typecode, category),
        "kind": kind, "first_ts": float(leg["ts"].iloc[0]), "last_ts": float(leg["ts"].iloc[-1]),
        "min_dist_nm": float(leg["dist_nm"].min()),
        "landing_ts": landing.ts if landing else None, "landing_runway": landing.runway if landing else None,
        "landing_method": landing.method if landing else None,
        "takeoff_ts": takeoff.ts if takeoff else None, "takeoff_runway": takeoff.runway if takeoff else None,
        "n_holds": sum(1 for e in events if e["type"] == "hold"), "hold_s": hold_s,
        "hold_fuel_kg": fuel_total if fuel_known else None, "hold_co2_kg": co2_total if fuel_known else None,
        "n_go_arounds": sum(1 for e in events if e["type"] == "go_around"),
        "diverted": diversion is not None, "diverted_to": diversion.diverted_to if diversion else None,
        "n_emergencies": len(emergencies), "n_points": int(len(leg)), "source": source,
    }
    for ring in cfg["area"]["asma_rings_nm"]:
        r = int(ring)
        flight[f"t_in{r}"], flight[f"t_out{r}"] = ring_dwell(leg, ring)
        entry = ring_entry(leg, ring, landing.ts) if landing else None
        flight[f"asma{r}_entry_ts"] = entry[0] if entry else None
        flight[f"asma{r}_sector"] = sector(entry[1]) if entry else None
        flight[f"asma{r}_s"] = (landing.ts - entry[0]) if entry else None
        flight[f"asma{r}_unimpeded_s"] = None
        flight[f"asma{r}_add_s"] = None
    return LegResult(flight=flight, events=events)


def load_airports(ref_dir: str | Path) -> pd.DataFrame | None:
    path = Path(ref_dir) / "airports.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, usecols=["ident", "type", "latitude_deg", "longitude_deg", "iata_code", "iso_country"])
    return df[df["type"].isin(["large_airport", "medium_airport"])].reset_index(drop=True)


def analyze_aircraft(frame: pd.DataFrame, cfg: Config, airports: pd.DataFrame | None = None,
                     source: str = "history", stats: dict | None = None) -> list[LegResult]:
    out: list[LegResult] = []
    prepared = prepare(frame, cfg)
    for leg in split_legs(prepared, cfg):
        reason = is_excluded(leg, cfg)
        if stats is not None:
            stats[reason or "kept"] = stats.get(reason or "kept", 0) + 1
        if reason:
            continue
        if leg["dist_nm"].min() > 100:
            continue
        try:
            out.append(analyze_leg(leg, cfg, airports, source))
        except Exception:  # noqa: BLE001 - one bad leg must not stop a backfill
            log.exception("failed to analyse leg %s", leg_id(leg))
    return out


def results_to_frames(results: list[LegResult]) -> tuple[pd.DataFrame, pd.DataFrame]:
    from ..storage.schema import columns

    flights = pd.DataFrame([r.flight for r in results], columns=columns("flights"))
    events = pd.DataFrame([e for r in results for e in r.events], columns=columns("events"))
    return flights, events
