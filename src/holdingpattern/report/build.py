"""Build the self-contained "Chennai Skies" HTML report from stored flights and events."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..config import Config
from ..processing.analyze import airline_of
from .svg import column_chart, hbar_chart, line_chart, map_chart

HERE = Path(__file__).parent
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def _utc_midnight(d: dt.date) -> float:
    return dt.datetime.combine(d, dt.time(), tzinfo=dt.timezone.utc).timestamp()


def _local(ts: float | None, tz: ZoneInfo, fmt: str = "%d %b %H:%M") -> str:
    if ts is None or (isinstance(ts, float) and np.isnan(ts)):
        return "–"
    return dt.datetime.fromtimestamp(float(ts), tz).strftime(fmt)


def _num(v, digits: int = 0, unit: str = "") -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "–"
    return f"{v:,.{digits}f}{unit}"


def _s(v) -> str:
    """Display string for possibly-missing text values (None/NaN -> en dash)."""
    if v is None or (isinstance(v, float) and np.isnan(v)) or v == "":
        return "–"
    return str(v)


def _laps(n) -> str:
    return f"{n} lap" if n == 1 else f"{n} laps"


FEATURE_LABELS = {
    "inbound_100nm": "arrivals already inbound", "airborne_100nm": "aircraft within 100 NM",
    "airborne_40nm": "aircraft within 40 NM", "holding_now": "aircraft holding now",
    "arrivals_60m": "landings in the last hour", "departures_60m": "departures in the last hour",
    "recent_add_min": "delay of the last arrivals", "sector_idx": "entry direction", "wake_heavy": "heavy aircraft",
    "runway_idx": "landing runway", "dow": "day of week", "time_of_day": "time of day",
    "wind_kt": "wind", "gust_kt": "gusts", "vis_m": "visibility", "ceiling_ft": "cloud base",
    "has_ts": "thunderstorms", "has_rain": "rain", "has_obscuration": "haze, fog or smoke", "crosswind_kt": "crosswind",
}


def _readable_importance(items: list[dict]) -> list[dict]:
    merged: dict[str, float] = {}
    for it in items:
        key = "time_of_day" if it["feature"] in ("hour_sin", "hour_cos") else it["feature"]
        merged[key] = merged.get(key, 0.0) + it["mae_increase_min"]
    return [{"label": FEATURE_LABELS.get(k, k.replace("_", " ")), "value": v}
            for k, v in sorted(merged.items(), key=lambda kv: -kv[1])]


def _alt100(v) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "–"
    return f"{round(float(v) / 100) * 100:,.0f}"


def _compass(brg: float) -> str:
    return COMPASS[int(((brg + 22.5) % 360) // 45)]


def _details(raw: str) -> dict:
    try:
        return json.loads(raw) if isinstance(raw, str) else {}
    except ValueError:
        return {}


def _parse_spotlight(spec: str | None, tz: ZoneInfo):
    if not spec:
        return None
    a, b = spec.split("/")
    start = dt.datetime.fromisoformat(a).replace(tzinfo=tz)
    end = dt.datetime.fromisoformat(b).replace(tzinfo=tz)
    return start, end


def report_context(store, cfg: Config, start: str, end: str, title: str = "Chennai Skies",
                   metrics_path: str | Path | None = None, spotlight: str | None = None,
                   flights: pd.DataFrame | None = None, events: pd.DataFrame | None = None) -> dict:
    """Everything the report shows (numbers, tables, SVG charts, map data) for a UTC date range."""
    ap = cfg.airport_obj
    tz = ZoneInfo(ap.timezone)
    d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    t0, t1 = _utc_midnight(d0), _utc_midnight(d1 + dt.timedelta(days=1))

    flights = store.read("flights") if flights is None else flights
    events = store.read("events") if events is None else events
    ref_ts = flights["landing_ts"].fillna(flights["takeoff_ts"]).fillna(flights["first_ts"])
    f = flights[(ref_ts >= t0) & (ref_ts < t1)].copy()
    e = events[(events["start_ts"] >= t0) & (events["start_ts"] < t1)].copy()
    e["d"] = e["details"].map(_details)
    e["kind"] = e["flight_id"].map(flights.set_index("flight_id")["kind"])
    # re-derive airline names so an updated airline table applies to stored data
    e["airline"] = e["callsign"].map(airline_of)
    f["airline"] = f["callsign"].map(airline_of)

    arrivals = f[f["kind"] == "arrival"].copy()
    departures = f[f["kind"] == "departure"]
    all_holds = e[e["type"] == "hold"]
    # holds by traffic for neighbouring airports (e.g. Tirupati) are not Chennai delays
    holds = all_holds[all_holds["kind"].isin(["arrival", "diversion"])].sort_values("duration_s", ascending=False)
    gas = e[e["type"].isin(["go_around", "touch_and_go"])].sort_values("start_ts")
    divs = e[e["type"] == "suspected_diversion"].sort_values("start_ts")
    emerg = e[e["type"] == "emergency_squawk"].sort_values("start_ts")

    add_min = arrivals["asma100_add_s"] / 60.0
    rw_share = arrivals["landing_runway"].value_counts(normalize=True)
    kpis = {
        "arrivals": len(arrivals), "departures": len(departures),
        "holds": len(holds), "flights_held": int(holds["flight_id"].nunique()),
        "hold_min": float(holds["duration_s"].sum() / 60.0),
        "fuel_t": float(holds["fuel_kg"].sum() / 1000.0), "co2_t": float(holds["co2_kg"].sum() / 1000.0),
        "go_arounds": int((gas["type"] == "go_around").sum()), "diversions": len(divs),
        "median_add": float(add_min.median()) if len(add_min.dropna()) else float("nan"),
        "p90_add": float(add_min.quantile(0.9)) if len(add_min.dropna()) else float("nan"),
        "median_asma100": float((arrivals["asma100_s"] / 60).median()) if len(arrivals) else float("nan"),
        "runway_main": rw_share.index[0] if len(rw_share) else "–",
        "runway_main_share": float(rw_share.iloc[0] * 100) if len(rw_share) else float("nan"),
        "n_days": (d1 - d0).days + 1,
        "other_holds": int(len(all_holds) - len(holds)),
    }

    # ---------------------------------------------------------------- daily (UTC days)
    days = [d0 + dt.timedelta(days=i) for i in range(kpis["n_days"])]
    day_of = lambda ts: dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).date()  # noqa: E731
    hold_by_day = holds.groupby(holds["start_ts"].map(day_of))["duration_s"].sum() / 60.0
    arr_by_day = arrivals.groupby(arrivals["landing_ts"].map(day_of)).size()
    add_by_day = arrivals.groupby(arrivals["landing_ts"].map(day_of))["asma100_add_s"].median() / 60.0
    day_labels = [d.strftime("%d") for d in days]
    daily_rows = [{"day": d.strftime("%a %d %b"), "arrivals": int(arr_by_day.get(d, 0)),
                   "hold_min": float(hold_by_day.get(d, 0.0)), "median_add": float(add_by_day.get(d, np.nan))}
                  for d in days]
    every = max(1, len(days) // 10)
    chart_hold_daily = column_chart(
        day_labels, [r["hold_min"] for r in daily_rows],
        [f'{r["day"]} · {r["arrivals"]} arrivals' for r in daily_rows],
        x_every=every, value_fmt=lambda v: f"{v:,.0f} min holding", aria="Holding minutes per day")
    chart_add_daily = line_chart(
        day_labels, [r["median_add"] for r in daily_rows], [r["day"] for r in daily_rows],
        x_every=every, value_fmt=lambda v: f"{v:.1f} min", aria="Median extra arrival time per day")

    # ---------------------------------------------------------------- hour of day (local)
    entry_hour = arrivals["asma100_entry_ts"].map(lambda ts: dt.datetime.fromtimestamp(ts, tz).hour if pd.notna(ts) else None)
    by_hour = (arrivals.assign(h=entry_hour).dropna(subset=["h"]).groupby("h")
               .agg(n=("flight_id", "size"), add=("asma100_add_s", "median")))
    hour_rows = [{"hour": h, "n": int(by_hour["n"].get(h, 0)),
                  "median_add": float(by_hour["add"].get(h, np.nan) / 60.0) if h in by_hour.index else float("nan")}
                 for h in range(24)]
    worst = max(range(24), key=lambda h: -1 if np.isnan(hour_rows[h]["median_add"]) else hour_rows[h]["median_add"])
    chart_hour = column_chart(
        [f"{h:02d}" for h in range(24)], [0 if np.isnan(r["median_add"]) else r["median_add"] for r in hour_rows],
        [f'{r["hour"]:02d}:00–{r["hour"]:02d}:59 IST · {r["n"]} arrivals' for r in hour_rows],
        x_every=3, value_fmt=lambda v: f"{v:.1f} min", emphasis={worst}, aria="Median extra arrival time by hour")

    # ---------------------------------------------------------------- airlines
    held_by_airline = holds.groupby(holds["airline"].fillna("Other"))["duration_s"].sum() / 60.0
    arr_by_airline = arrivals.groupby(arrivals["airline"].fillna("Other")).size()
    top = held_by_airline.sort_values(ascending=False).head(8)
    airline_rows = [{"airline": a, "hold_min": float(m), "arrivals": int(arr_by_airline.get(a, 0)),
                     "holds": int((holds["airline"] == a).sum())} for a, m in top.items()]
    chart_airlines = hbar_chart(
        [r["airline"] for r in airline_rows], [r["hold_min"] for r in airline_rows],
        [f'{r["airline"]} · {r["holds"]} holds · {r["arrivals"]} arrivals' for r in airline_rows],
        value_fmt=lambda v: f"{v:,.0f} min", aria="Holding minutes by airline") if airline_rows else ""

    # ---------------------------------------------------------------- map
    map_holds = [{
        "path": r.d.get("path", []),
        "v": f"{r.duration_s / 60:.1f} min hold",
        "l": f"{r.callsign} · {_s(r.typecode)} · {_local(r.start_ts, tz)} IST · {_laps(r.d.get('n_laps', 0))} at ~{_alt100(r.alt_ft)} ft",
    } for r in holds.itertuples() if r.d.get("path")]
    map_gas = [{"lat": r.lat, "lon": r.lon, "v": "Go-around" if r.type == "go_around" else "Touch-and-go",
                "l": f"{r.callsign} · runway {r.runway or '?'} · {_local(r.start_ts, tz)} IST"} for r in gas.itertuples()]
    map_divs = [{"path": r.d.get("path", []), "v": f"Diverted to {r.d.get('diverted_to') or 'unknown'}",
                 "l": f"{r.callsign} · left the Chennai approach at {_local(r.start_ts, tz)} IST"}
                for r in divs.itertuples() if r.d.get("path")]
    basemap = _load_basemap()
    chart_map = map_chart(basemap, ap, map_holds, map_gas, map_divs, aria="Map of holds, go-arounds and diversions")
    chart_map_mobile = map_chart(basemap, ap, map_holds, map_gas, map_divs, radius_nm=62, width=600, height=760,
                                 ui=1.75, clip_id="mapclip-m", aria="Map of holds, go-arounds and diversions near the airport")

    # ---------------------------------------------------------------- tables
    def hold_row(r):
        d = r.d
        return {
            "when": _local(r.start_ts, tz), "callsign": r.callsign, "airline": _s(r.airline), "type": _s(r.typecode),
            "minutes": f"{r.duration_s / 60:.1f}", "laps": d.get("n_laps", "–"), "shape": d.get("shape", "–"),
            "alt": _alt100(r.alt_ft), "where": f"{_num(r.dist_nm)} NM {_compass(d.get('bearing_deg', 0))}",
            "fuel": _num(r.fuel_kg), "co2": _num(r.co2_kg),
        }

    tables = {
        "holds": [hold_row(r) for r in holds.head(15).itertuples()],
        "go_arounds": [{"when": _local(r.start_ts, tz), "callsign": r.callsign, "type": _s(r.typecode),
                        "kind": "Go-around" if r.type == "go_around" else "Touch-and-go", "runway": r.runway or "–",
                        "low": _num(max(0.0, r.d.get("min_height_ft") or 0.0)), "climb": _num(r.d.get("climb_ft"))} for r in gas.itertuples()],
        "diversions": [{"when": _local(r.start_ts, tz), "callsign": r.callsign, "type": _s(r.typecode),
                        "to": r.d.get("diverted_to") or "unknown", "reason": r.d.get("reason", "–").replace("_", " ")}
                       for r in divs.itertuples()],
        "emergencies": [{"when": _local(r.start_ts, tz), "callsign": r.callsign, "type": _s(r.typecode),
                         "squawk": " · ".join(x for x in (r.d.get("squawk"), r.d.get("emergency")) if x and x != "none") or "–", "minutes": f"{(r.duration_s or 0) / 60:.0f}"}
                        for r in emerg.itertuples()],
        "daily": daily_rows, "hours": hour_rows, "airlines": airline_rows,
    }

    # ---------------------------------------------------------------- spotlight
    spot = None
    window = _parse_spotlight(spotlight, tz)
    if window:
        s0, s1 = window[0].timestamp(), window[1].timestamp()
        ev = e[(e["start_ts"] >= s0) & (e["start_ts"] < s1)].sort_values("start_ts")
        arr_w = arrivals[(arrivals["landing_ts"] >= s0) & (arrivals["landing_ts"] < s1)]
        hours_mask = arrivals["landing_ts"].map(lambda ts: dt.datetime.fromtimestamp(ts, tz).hour)
        h0, h1 = window[0].hour, window[1].hour
        same_hours = hours_mask.map(lambda h: (h >= h0 or h < h1) if h0 > h1 else (h0 <= h < h1))
        rest = arrivals[same_hours & ~arrivals.index.isin(arr_w.index)]
        timeline = []
        for r in ev.itertuples():
            d = r.d
            if r.type == "hold":
                what = f"held {r.duration_s / 60:.0f} min ({_laps(d.get('n_laps', 0))}) at ~{_alt100(r.alt_ft)} ft, {_num(r.dist_nm)} NM {_compass(d.get('bearing_deg', 0))}"
            elif r.type == "suspected_diversion":
                what = f"gave up on Chennai and diverted to {d.get('diverted_to') or 'an unknown airport'}"
            elif r.type in ("go_around", "touch_and_go"):
                what = f"went around from runway {r.runway or '?'}"
            else:
                what = f"squawked {d.get('squawk', '?')}"
            timeline.append({"when": _local(r.start_ts, tz, "%d %b %H:%M"), "callsign": r.callsign, "what": what})
        spot = {
            "label": f"{window[0]:%d %b %H:%M} – {window[1]:%d %b %H:%M} IST",
            "arrivals": len(arr_w), "events": timeline,
            "median_add": float(arr_w["asma100_add_s"].median() / 60) if len(arr_w) else float("nan"),
            "baseline_add": float(rest["asma100_add_s"].median() / 60) if len(rest) else float("nan"),
            "hold_min": float(ev.loc[ev["type"] == "hold", "duration_s"].sum() / 60),
        }

    # ---------------------------------------------------------------- model card
    model = None
    if metrics_path and Path(metrics_path).exists():
        m = json.loads(Path(metrics_path).read_text())
        bars = [("Training median", m["baseline_median"]["mae_min"]), ("Median by hour", m["baseline_hour_of_day"]["mae_min"]),
                ("HoldingPattern model", m["model"]["mae_min"])]
        model = {
            "m": m,
            "importance": _readable_importance(m.get("feature_importance", []))[:6],
            "chart": hbar_chart([b[0] for b in bars], [b[1] for b in bars], [f"{b[0]} · mean absolute error" for b in bars],
                                value_fmt=lambda v: f"{v:.2f} min", emphasis={2}, label_w=150, aria="Model error vs baselines"),
        }

    map_data = {
        "holds": [{"c": r.callsign, "a": r.airline, "t": _s(r.typecode), "s": float(r.start_ts), "e": float(r.end_ts),
                   "min": round(r.duration_s / 60, 1), "laps": r.d.get("n_laps"), "shape": r.d.get("shape"),
                   "alt": None if pd.isna(r.alt_ft) else int(round(r.alt_ft, -2)), "dist": round(float(r.dist_nm), 1),
                   "fuel": None if pd.isna(r.fuel_kg) else round(float(r.fuel_kg)),
                   "co2": None if pd.isna(r.co2_kg) else round(float(r.co2_kg)),
                   "path": r.d.get("path", [])} for r in holds.itertuples()],
        "go_arounds": [{"c": r.callsign, "t": _s(r.typecode), "s": float(r.start_ts), "lat": r.lat, "lon": r.lon,
                        "rw": r.runway, "kind": r.type} for r in gas.itertuples()],
        "diversions": [{"c": r.callsign, "t": _s(r.typecode), "s": float(r.start_ts), "to": r.d.get("diverted_to"),
                        "path": r.d.get("path", [])} for r in divs.itertuples()],
    }
    return dict(
        title=title, airport=ap, period=f"{d0:%d %b} – {d1:%d %b %Y}", period_short=f"{d0:%b %Y}",
        generated=dt.datetime.now(tz).strftime("%d %b %Y %H:%M IST"), k=kpis, tables=tables,
        chart_map=chart_map, chart_map_mobile=chart_map_mobile, chart_hold_daily=chart_hold_daily, chart_add_daily=chart_add_daily,
        chart_hour=chart_hour, chart_airlines=chart_airlines, worst_hour=worst, spot=spot, model=model,
        n_flights=len(f), cfg=cfg, map_data=map_data,
    )


def build_report(store, cfg: Config, start: str, end: str, out_path: str | Path, title: str = "Chennai Skies",
                 metrics_path: str | Path | None = None, spotlight: str | None = None) -> Path:
    ctx = report_context(store, cfg, start, end, title, metrics_path, spotlight)
    env = Environment(loader=FileSystemLoader(HERE), autoescape=select_autoescape(["html"]))
    env.filters["num"] = _num
    html = env.get_template("template.html").render(**ctx)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def _load_basemap() -> dict:
    path = HERE / "basemap.json"
    return json.loads(path.read_text()) if path.exists() else {"land": [], "airports": []}
