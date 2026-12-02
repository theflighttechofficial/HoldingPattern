"""Event detectors. All operate on one prepared flight leg (see ``tracks.prepare``)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from ..config import Airport, Config
from ..geo import angle_diff, bbox_diagonal_km, bearing_deg, cross_track_km, haversine_km
from .tracks import continuous_segments, resample

EMERGENCY_SQUAWKS = {"7500", "7600", "7700"}


# --------------------------------------------------------------------------- results

@dataclass
class Landing:
    ts: float
    runway: str | None
    lat: float
    lon: float
    method: str  # "ground" (saw the aircraft on the ground) or "extrapolated" (coverage ended low)


@dataclass
class Takeoff:
    ts: float
    runway: str | None
    lat: float
    lon: float
    method: str


@dataclass
class Hold:
    start_ts: float
    end_ts: float
    duration_s: float
    n_laps: int
    direction: str          # "right" (clockwise) or "left"
    shape: str              # "racetrack" or "orbit"
    alt_min_ft: float
    alt_max_ft: float
    alt_mean_ft: float
    lat: float
    lon: float
    dist_nm: float
    bearing_deg: float
    path: list = field(default_factory=list, repr=False)       # [[lat, lon, alt_ft], ...] ~15 s spacing
    samples: dict = field(default_factory=dict, repr=False)    # resampled arrays for fuel integration

    def to_details(self) -> dict:
        d = asdict(self)
        d.pop("samples", None)
        return d


@dataclass
class GoAround:
    ts: float
    kind: str               # "go_around" or "touch_and_go"
    runway: str | None
    min_height_ft: float
    climb_ft: float
    lat: float
    lon: float


@dataclass
class Diversion:
    ts: float
    diverted_to: str | None
    last_lat: float
    last_lon: float
    last_alt_ft: float | None
    reason: str


@dataclass
class Emergency:
    start_ts: float
    end_ts: float
    squawk: str | None
    emergency: str | None


# --------------------------------------------------------------------------- helpers

def circular_mean_deg(values) -> float:
    v = np.radians(np.asarray(values, dtype=float))
    v = v[~np.isnan(v)]
    if v.size == 0:
        return float("nan")
    return float((np.degrees(np.arctan2(np.sin(v).mean(), np.cos(v).mean())) + 360.0) % 360.0)


def match_runway(lat: float, lon: float, track: float, airport: Airport, max_angle: float, max_xtrack_km: float):
    """Best runway for a position + track, or None. Returns (ident, angle_err, xtrack_km)."""
    if np.isnan(track):
        return None
    best, best_score = None, np.inf
    for rw in airport.runways:
        ang = abs(float(angle_diff(track, rw.heading_true)))
        if ang > max_angle:
            continue
        xt = abs(float(cross_track_km(lat, lon, rw.lat, rw.lon, rw.heading_true)))
        if xt > max_xtrack_km:
            continue
        score = ang / max_angle + xt / max_xtrack_km
        if score < best_score:
            best, best_score = (rw.ident, ang, xt), score
    return best


def _ground(df: pd.DataFrame) -> pd.Series:
    return df["ground_like"] if "ground_like" in df else df["on_ground"]


def _runway_from_roll(rows: pd.DataFrame, airport: Airport) -> str | None:
    """Runway from the take-off or landing roll: fast ground fixes give a clean runway heading."""
    roll = rows[_ground(rows) & (rows["gs"].fillna(0) >= 40) & (rows["dist_km"] <= 4.5) & rows["track"].notna()]
    if len(roll) < 2:
        return None
    trk = circular_mean_deg(roll["track"])
    mid = roll.iloc[len(roll) // 2]
    m = match_runway(float(mid["lat"]), float(mid["lon"]), trk, airport, 15, 0.45)
    return m[0] if m else None


def _runway_for_window(win: pd.DataFrame, airport: Airport, cfg: Config) -> str | None:
    lc = cfg["landing"]
    win = win[~win["on_ground"] & win["track"].notna()]
    if win.empty:
        return None
    trk = circular_mean_deg(win["track"])
    row = win.iloc[len(win) // 2]
    m = match_runway(row["lat"], row["lon"], trk, airport, lc["runway_max_angle_deg"], lc["runway_max_xtrack_km"])
    return m[0] if m else None


# --------------------------------------------------------------------------- landing / take-off

def detect_landing(leg: pd.DataFrame, airport: Airport, cfg: Config) -> Landing | None:
    lc = cfg["landing"]
    gnd = _ground(leg)
    air = ~gnd
    near_low = air & (leg["dist_km"] <= lc["max_dist_km"]) & (leg["height_ft"] <= lc["max_height_ft"])
    if not near_low.any():
        return None
    last = near_low[near_low].index[-1]
    t_last = leg.at[last, "ts"]
    after = leg.loc[last + 1:]
    ground = after[_ground(after) & (after["dist_km"] <= 6.0)]
    if not ground.empty and ground["ts"].iloc[0] - t_last <= lc["max_gap_to_ground_s"]:
        td = ground.iloc[0]
        ts, lat, lon, method = float(td["ts"]), float(td["lat"]), float(td["lon"]), "ground"
        h = float(leg.at[last, "height_ft"])
        if ts - t_last > 20 and not np.isnan(h):
            # coverage gap before the first ground fix: estimate touchdown from the descent
            vr = leg.at[last, "vrate"]
            sink = -float(vr) if pd.notna(vr) and vr < -100 else 700.0
            ts = min(ts, float(t_last + max(h, 0.0) / sink * 60.0))
    else:
        later_air = after[~_ground(after)]
        if not later_air.empty and (
            later_air["height_ft"].max() > lc["max_height_ft"] or later_air["dist_km"].max() > lc["max_dist_km"] + 3
        ):
            return None
        h = float(leg.at[last, "height_ft"])
        if np.isnan(h) or h > 800:
            return None  # coverage ended too high to call it a landing
        vr = leg.at[last, "vrate"]
        sink = -float(vr) if pd.notna(vr) and vr < -100 else 700.0
        ts = float(t_last + min(h / sink * 60.0, 120.0))
        lat, lon, method = float(leg.at[last, "lat"]), float(leg.at[last, "lon"]), "extrapolated"
    runway = _runway_from_roll(leg[(leg["ts"] >= ts - 5) & (leg["ts"] <= ts + 90)], airport)
    if runway is None:
        final = leg[(leg["ts"] >= ts - 180) & (leg["ts"] <= ts) & (leg["dist_km"] <= 15) & (leg["height_ft"] <= 2500)]
        runway = _runway_for_window(final, airport, cfg)
    return Landing(ts=ts, runway=runway, lat=lat, lon=lon, method=method)


def detect_takeoff(leg: pd.DataFrame, airport: Airport, cfg: Config) -> Takeoff | None:
    lc = cfg["landing"]
    gnd = _ground(leg)
    air = ~gnd
    near_low = air & (leg["dist_km"] <= lc["max_dist_km"]) & (leg["height_ft"] <= lc["max_height_ft"])
    if not near_low.any():
        return None
    first = near_low[near_low].index[0]
    t_first = leg.at[first, "ts"]
    before = leg.loc[: first - 1]
    ground = before[_ground(before) & (before["dist_km"] <= 6.0)]
    if not ground.empty and t_first - ground["ts"].iloc[-1] <= lc["max_gap_to_ground_s"]:
        lo = ground.iloc[-1]
        ts, lat, lon, method = float(lo["ts"]), float(lo["lat"]), float(lo["lon"]), "ground"
        h = float(leg.at[first, "height_ft"])
        if t_first - ts > 20 and not np.isnan(h):
            # receivers often miss the take-off roll: estimate lift-off from the initial climb
            vr = leg.at[first, "vrate"]
            climb = float(vr) if pd.notna(vr) and vr > 100 else 1500.0
            ts = max(ts, float(t_first - max(h, 0.0) / climb * 60.0))
    else:
        earlier_air = before[~_ground(before)]
        if not earlier_air.empty and (
            earlier_air["height_ft"].max() > lc["max_height_ft"] or earlier_air["dist_km"].max() > lc["max_dist_km"] + 3
        ):
            return None
        nxt = leg[(leg["ts"] > t_first) & (leg["ts"] <= t_first + 90) & air]
        h = float(leg.at[first, "height_ft"])
        if nxt.empty or np.isnan(h) or nxt["height_ft"].max() <= h + 200 or h > 800:
            return None
        vr = leg.at[first, "vrate"]
        climb = float(vr) if pd.notna(vr) and vr > 100 else 1500.0
        ts = float(t_first - min(h / climb * 60.0, 120.0))
        lat, lon, method = float(leg.at[first, "lat"]), float(leg.at[first, "lon"]), "extrapolated"
    runway = _runway_from_roll(leg[(leg["ts"] >= ts - 90) & (leg["ts"] <= ts + 5)], airport)
    if runway is None:
        initial = leg[(leg["ts"] >= t_first) & (leg["ts"] <= t_first + 75) & (leg["dist_km"] <= 12)
                      & (leg["height_ft"] <= 2500)]
        runway = _runway_for_window(initial, airport, cfg)
    return Takeoff(ts=ts, runway=runway, lat=lat, lon=lon, method=method)


# --------------------------------------------------------------------------- holding

def _find_laps(s: dict, hc: dict) -> list[tuple[int, int, int]]:
    """Greedy scan for windows whose net turn reaches ``min_turn_deg`` while staying compact.

    A racetrack lap or a 360-degree orbit both turn ~360 degrees and return close to their
    start. Normal arrival routings (downwind-base-final, trombones, S-turns) do not.
    """
    theta, lat, lon = s["theta"], s["lat"], s["lon"]
    n = len(theta)
    step = float(s["ts"][1] - s["ts"][0]) if n > 1 else 1.0
    w = int(hc["max_lap_s"] / step)
    laps = []
    i = 0
    while i < n - 1:
        jmax = min(n - 1, i + w)
        rel = theta[i + 1: jmax + 1] - theta[i]
        hit = np.flatnonzero(np.abs(rel) >= hc["min_turn_deg"])
        if hit.size == 0:
            i += 1
            continue
        j = i + 1 + int(hit[0])
        closure = float(haversine_km(lat[i], lon[i], lat[j], lon[j]))
        diameter = bbox_diagonal_km(lat[i: j + 1], lon[i: j + 1])
        if closure <= hc["max_lap_closure_km"] and diameter <= hc["max_lap_diameter_km"]:
            laps.append((i, j, int(np.sign(rel[hit[0]]))))
            i = j
        else:
            i += 1
    return laps


def _straight_runs(theta: np.ndarray, step: float, rate_dps: float, min_s: float) -> int:
    rate = np.abs(np.gradient(theta, step)) if len(theta) > 2 else np.zeros_like(theta)
    straight = rate < rate_dps
    runs, cur = 0, 0
    for flag in straight:
        cur = cur + 1 if flag else 0
        if cur * step >= min_s and (cur - 1) * step < min_s:
            runs += 1
    return runs


def detect_holds(leg: pd.DataFrame, airport: Airport, cfg: Config) -> list[Hold]:
    hc = cfg["holding"]
    mask = (
        (~leg["on_ground"]).to_numpy()
        & (leg["height_ft"].fillna(-1).to_numpy() >= hc["min_height_ft"])
        & (leg["dist_nm"].to_numpy() <= hc["max_dist_nm"])
    )
    holds: list[Hold] = []
    for seg in continuous_segments(leg, mask, hc["max_sample_gap_s"]):
        if seg["ts"].iloc[-1] - seg["ts"].iloc[0] < 180:
            continue
        s = resample(seg, hc["resample_s"])
        laps = _find_laps(s, hc)
        if not laps:
            continue
        # merge laps into episodes
        episodes: list[list[tuple[int, int, int]]] = [[laps[0]]]
        for lap in laps[1:]:
            prev_end = episodes[-1][-1][1]
            if (s["ts"][lap[0]] - s["ts"][prev_end]) <= hc["merge_gap_s"] and lap[2] == episodes[-1][-1][2]:
                episodes[-1].append(lap)
            else:
                episodes.append([lap])
        for ep in episodes:
            a, b = ep[0][0], ep[-1][1]
            sl = slice(a, b + 1)
            ts = s["ts"][sl]
            theta = s["theta"][sl]
            alt = s["alt_ft"][sl]
            lat_c, lon_c = float(np.mean(s["lat"][sl])), float(np.mean(s["lon"][sl]))
            dist_nm = float(haversine_km(lat_c, lon_c, airport.lat, airport.lon) / 1.852)
            brg = float(bearing_deg(airport.lat, airport.lon, lat_c, lon_c))
            n_laps = max(1, int(round(abs(theta[-1] - theta[0]) / 360.0)))
            step = float(hc["resample_s"])
            straights = _straight_runs(theta, step, hc["straight_turn_rate_dps"], hc["min_straight_s"])
            shape = "racetrack" if straights >= max(2, n_laps) else "orbit"
            stride = max(1, int(15 / step))
            path = [[round(float(la), 5), round(float(lo), 5), None if np.isnan(al) else int(al)]
                    for la, lo, al in zip(s["lat"][sl][::stride], s["lon"][sl][::stride], alt[::stride])]
            samples = {k: v[sl] for k, v in s.items()}
            holds.append(Hold(
                start_ts=float(ts[0]), end_ts=float(ts[-1]), duration_s=float(ts[-1] - ts[0]), n_laps=n_laps,
                direction="right" if ep[0][2] > 0 else "left", shape=shape,
                alt_min_ft=float(np.nanmin(alt)), alt_max_ft=float(np.nanmax(alt)), alt_mean_ft=float(np.nanmean(alt)),
                lat=lat_c, lon=lon_c, dist_nm=dist_nm, bearing_deg=brg, path=path, samples=samples,
            ))
    return holds


# --------------------------------------------------------------------------- go-arounds

def _runs(index: np.ndarray, max_jump: int = 3) -> list[np.ndarray]:
    if index.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(index) > max_jump) + 1
    return np.split(index, breaks)


def detect_go_arounds(leg: pd.DataFrame, airport: Airport, cfg: Config) -> list[GoAround]:
    """Approach to low height near the runway, then a sustained climb without a ground stop.

    Guards against departures and data glitches: the aircraft must be flying at approach
    speed (>= 90 kt at the low point, median >= 100 kt before it), airborne for the whole
    preceding window, and clearly descending into the low point.
    """
    gc = cfg["go_around"]
    gnd = _ground(leg)
    air = ~gnd
    cand = air & (leg["dist_km"] <= gc["approach_dist_km"]) & (leg["height_ft"] <= gc["low_height_ft"])
    events: list[GoAround] = []
    for run in _runs(leg.index[cand].to_numpy()):
        sub = leg.loc[run]
        m = sub["height_ft"].idxmin()
        tm, hm = float(leg.at[m, "ts"]), float(leg.at[m, "height_ft"])
        if not (leg.at[m, "gs"] >= 90):
            continue
        prior = leg[(leg["ts"] >= tm - 150) & (leg["ts"] < tm)]
        if len(prior) < 3 or _ground(prior).any() or prior["gs"].median() < 100:
            continue
        early = prior[prior["ts"] <= tm - 45]
        if early.empty or early["height_ft"].max() < hm + gc["min_prior_descent_ft"]:
            continue
        post = leg[(leg["ts"] > tm) & (leg["ts"] <= tm + gc["window_s"])]
        climb = post[~_ground(post) & (post["height_ft"] >= hm + gc["min_climb_ft"]) & (post["gs"].fillna(0) >= 100)]
        if climb.empty:
            continue
        t_climb = climb["ts"].iloc[0]
        between = post[post["ts"] < t_climb]
        if (between["gs"].fillna(999) < 60).any():
            continue  # stopped on the ground: landing then a separate departure
        touched = between[between["on_ground"]]
        around = leg[(leg["ts"] >= tm - 30) & (leg["ts"] <= tm + 30) & air]
        trk = circular_mean_deg(around["track"])
        rw = match_runway(float(leg.at[m, "lat"]), float(leg.at[m, "lon"]), trk, airport, 30, 2.5)
        events.append(GoAround(
            ts=tm, kind="touch_and_go" if not touched.empty else "go_around", runway=rw[0] if rw else None,
            min_height_ft=hm, climb_ft=float(post.loc[~_ground(post), "height_ft"].max() - hm),
            lat=float(leg.at[m, "lat"]), lon=float(leg.at[m, "lon"]),
        ))
    merged: list[GoAround] = []
    for ev in events:
        if merged and ev.ts - merged[-1].ts < 120:
            continue
        merged.append(ev)
    return merged


# --------------------------------------------------------------------------- diversions

def _landing_airport(leg: pd.DataFrame, airports: pd.DataFrame | None):
    """(code, lat, lon) of the airport where the leg ends on or near the ground, else None."""
    end = leg.iloc[-1]
    low = bool(_ground(leg).iloc[-5:].any()) or (pd.notna(end["alt_ft"]) and end["alt_ft"] < 3000)
    if not low or airports is None or airports.empty:
        return None, low
    d = haversine_km(airports["latitude_deg"].to_numpy(), airports["longitude_deg"].to_numpy(), end["lat"], end["lon"])
    k = int(np.argmin(d))
    if d[k] > 15:
        return None, low
    row = airports.iloc[k]
    code = row["iata_code"] if isinstance(row["iata_code"], str) and row["iata_code"] else row["ident"]
    return (code, float(row["latitude_deg"]), float(row["longitude_deg"])), low


def detect_suspected_diversion(
    leg: pd.DataFrame,
    airport: Airport,
    cfg: Config,
    landing: Landing | None,
    takeoff: Takeoff | None,
    airports: pd.DataFrame | None = None,
    holds: list[Hold] | None = None,
) -> Diversion | None:
    """An aircraft that set up for the airport but left and did not land there.

    "Set up" means descending and inbound below ``approach_max_alt_ft`` within
    ``approach_dist_nm`` of the airport, or holding nearby. A hold only counts when this
    airport is the nearest major airport to it (within ``max_hold_dist_nm``); without an
    airport list, within ``hold_dist_nm``.
    """
    if landing is not None or takeoff is not None:
        return None
    dc = cfg["diversion"]
    air = ~_ground(leg)
    inbound_brg = (leg["brg_from_apt"] + 180.0) % 360.0
    inbound = np.abs(angle_diff(leg["track"].fillna(-999), inbound_brg)) <= 75
    descending = leg["vrate"].fillna(0) <= -300
    approach = (
        air & (leg["dist_nm"] <= dc["approach_dist_nm"]) & (leg["alt_ft"] <= dc["approach_max_alt_ft"])
        & inbound & descending
    )
    dest, landed_low = _landing_airport(leg, airports)
    hold_ends = []
    for h in holds or []:
        if h.dist_nm > dc.get("max_hold_dist_nm", 80):
            continue
        if airports is not None and not airports.empty:
            # the hold must be nearer to this airport than to any other major airport
            # (traffic for Tirupati, 47 NM away, often holds 40-80 NM from Chennai)
            lat_a, lon_a = airports["latitude_deg"].to_numpy(), airports["longitude_deg"].to_numpy()
            not_self = haversine_km(lat_a, lon_a, airport.lat, airport.lon) > 3.0
            d_other = haversine_km(lat_a[not_self], lon_a[not_self], h.lat, h.lon) / 1.852
            if d_other.size and d_other.min() < h.dist_nm:
                continue
        elif h.dist_nm > dc.get("hold_dist_nm", 40):
            continue
        hold_ends.append(h.end_ts)
    if approach.sum() < 3 and not hold_ends:
        return None
    candidates = ([float(leg.loc[approach, "ts"].max())] if approach.sum() >= 3 else []) + hold_ends
    t_last = max(candidates)
    after = leg[leg["ts"] > t_last]
    if after.empty or after["dist_nm"].max() < dc["exit_dist_nm"]:
        return None
    end = leg.iloc[-1]
    return Diversion(
        ts=t_last, diverted_to=dest[0] if dest else None, last_lat=float(end["lat"]), last_lon=float(end["lon"]),
        last_alt_ft=None if pd.isna(end["alt_ft"]) else float(end["alt_ft"]),
        reason="landed_elsewhere" if dest else ("left_area_low" if landed_low else "left_area"),
    )


# --------------------------------------------------------------------------- emergencies

def detect_emergencies(leg: pd.DataFrame, min_s: float = 30.0) -> list[Emergency]:
    """Emergency squawks (7500/7600/7700) or emergency status, ignoring blips shorter than ``min_s``
    (a code dialled through by mistake, or a single corrupted message)."""
    sq = leg["squawk"].astype("string").fillna("")
    em = leg["emergency"].astype("string").fillna("none")
    active = (sq.isin(EMERGENCY_SQUAWKS) | ~em.isin(["none", ""])).to_numpy()
    out: list[Emergency] = []
    for run in _runs(np.flatnonzero(active), max_jump=1):
        a, b = run[0], run[-1]
        if float(leg["ts"].iloc[b] - leg["ts"].iloc[a]) < min_s:
            continue
        out.append(Emergency(
            start_ts=float(leg["ts"].iloc[a]), end_ts=float(leg["ts"].iloc[b]),
            squawk=str(sq.iloc[a]) or None, emergency=str(em.iloc[a]),
        ))
    return out


# --------------------------------------------------------------------------- ASMA ring crossings

def ring_entry(leg: pd.DataFrame, ring_nm: float, until_ts: float, max_gap_s: float = 120.0):
    """Interpolated time and bearing where an inbound flight first crosses the ring, or None.

    Returns None when the first fix inside the ring is not preceded by a nearby fix outside
    it (coverage started inside the ring, so the transit time would be truncated).
    """
    view = leg[(leg["ts"] <= until_ts) & ~leg["on_ground"]]
    inside = (view["dist_nm"] <= ring_nm).to_numpy()
    if not inside.any() or inside[0]:
        return None
    k = int(np.argmax(inside))
    a, b = view.iloc[k - 1], view.iloc[k]
    if b["ts"] - a["ts"] > max_gap_s:
        return None
    span = a["dist_nm"] - b["dist_nm"]
    f = 0.0 if span <= 0 else (a["dist_nm"] - ring_nm) / span
    ts = float(a["ts"] + f * (b["ts"] - a["ts"]))
    brg = float(b["brg_from_apt"])
    return ts, brg


def ring_dwell(leg: pd.DataFrame, ring_nm: float):
    inside = leg[(leg["dist_nm"] <= ring_nm) & ~leg["on_ground"]]
    if inside.empty:
        return None, None
    return float(inside["ts"].iloc[0]), float(inside["ts"].iloc[-1])
