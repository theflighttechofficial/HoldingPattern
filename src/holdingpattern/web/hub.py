"""LiveHub: runs the stream processor on a position source and keeps what the website pushes.

The hub owns one :class:`StreamProcessor` wired to an in-memory bus. Each loop it pulls the
positions that are due from its source (a live poller, or a recorded day played back on the
wall clock), feeds them through the processor and turns the processor's messages into
website items: aircraft with a flight phase, trails, holds in progress, a feed of events
and the model's predictions. A new ``tick`` is built every ``snapshot_s`` seconds and the
SSE endpoint streams ticks and feed items to every connected browser.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..bus.memory import MemoryBus
from ..config import Config
from ..geo import KM_PER_NM, angle_diff, bearing_deg, haversine_km
from ..ml.turnaround import TURN_MAX_S
from ..processing.analyze import airline_of
from ..processing.stream import StreamProcessor
from .replays import _day_positions, filter_positions

log = logging.getLogger(__name__)

OTHER, ARRIVING, DEPARTING, HOLDING, GROUND = range(5)
FINAL_EVENTS = {"hold", "go_around", "touch_and_go", "suspected_diversion", "emergency_squawk"}


def _num(v, nd=None):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f):
        return None
    return round(f, nd) if nd is not None else f


class MemoryStore:
    """Keeps the most recent rows the processor writes; enough for the website, nothing on disk."""

    kind = "memory"

    def __init__(self, keep: int = 5000):
        self.tables: dict[str, deque] = defaultdict(lambda: deque(maxlen=keep))

    def write(self, table: str, df: pd.DataFrame) -> None:
        if df is not None and not df.empty:
            self.tables[table].extend(df.to_dict("records"))

    def read(self, table: str, where: str = "", params=None) -> pd.DataFrame:
        return pd.DataFrame(list(self.tables.get(table, [])))

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------- sources
class ReplaySource:
    """Plays recorded days through the live path.

    With ``align_clock`` the replay follows the wall clock: at 15:42 local time the hub shows
    15:42 on the recorded day (a different recorded day for each real day when several are
    given). Without it, the replay starts at ``start`` and runs ``speed`` times faster than
    real time, looping over the given days.
    """

    kind = "replay"

    def __init__(self, cfg: Config, raw_dir: str | Path, days: list[dt.date], speed: float = 1.0,
                 align_clock: bool = True, max_nm: float = 160.0, warmup_s: float = 3600.0,
                 clock=time.time):
        if not days:
            raise ValueError("ReplaySource needs at least one day")
        self.cfg = cfg
        self.raw_dir = Path(raw_dir)
        self.days = sorted(days)
        self.speed = float(speed)
        self.align_clock = align_clock
        self.max_nm = max_nm
        self.warmup_s = warmup_s
        self.clock = clock
        self.tz = ZoneInfo(cfg["airport"]["timezone"])
        self.wall0 = clock()
        self.data = None          # dict of numpy columns for the loaded local day
        self.day = None
        self.cursor = 0
        self.fed_until = None

    # local day [00:00, 24:00) of a recorded date, as epoch seconds
    def _day_bounds(self, day: dt.date) -> tuple[float, float]:
        a = dt.datetime.combine(day, dt.time(0), self.tz).timestamp()
        return a, a + 86400.0

    def target(self) -> tuple[dt.date, float]:
        wall = self.clock()
        if self.align_clock:
            now = dt.datetime.fromtimestamp(wall, self.tz)
            day = self.days[now.date().toordinal() % len(self.days)]
            a, _ = self._day_bounds(day)
            secs = now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
            return day, a + secs
        elapsed = (wall - self.wall0) * self.speed
        k, rem = divmod(elapsed, 86400.0)
        day = self.days[int(k) % len(self.days)]
        a, _ = self._day_bounds(day)
        return day, a + rem

    def _load(self, day: dt.date) -> None:
        ap = self.cfg.airport_obj
        a, b = self._day_bounds(day)
        parts = []
        for d in (dt.datetime.fromtimestamp(a, dt.timezone.utc).date(), dt.datetime.fromtimestamp(b - 1, dt.timezone.utc).date()):
            p = self.raw_dir / f"{d:%Y-%m-%d}"
            if p.exists() and str(p) not in [x for x, _ in parts]:
                parts.append((str(p), _day_positions(str(p), ap.lat, ap.lon, self.max_nm)))
        if parts:
            pos = pd.concat([df for _, df in parts], ignore_index=True)
            pos = filter_positions(pos[(pos["ts"] >= a - self.warmup_s) & (pos["ts"] < b)], self.cfg)
            pos = pos.sort_values("ts", kind="stable")
        else:
            pos = pd.DataFrame(columns=["ts"])
        cols = {}
        for c in pos.columns:
            s = pos[c]
            if isinstance(s.dtype, pd.CategoricalDtype):
                s = s.astype(object)
            cols[c] = s.where(s.notna(), None).to_numpy() if s.dtype == object else s.to_numpy()
        self.data = cols
        self.n = len(pos)
        self.ts = pos["ts"].to_numpy(dtype=float) if self.n else np.array([])
        self.day = day
        log.info("replay source loaded %s: %d positions", day, self.n)

    def _rows(self, i: int, j: int) -> list[dict]:
        keys = list(self.data)
        out = []
        for k in range(i, j):
            row = {}
            for key in keys:
                v = self.data[key][k]
                if isinstance(v, float) and math.isnan(v):
                    v = None
                elif isinstance(v, np.generic):
                    v = v.item()
                row[key] = v
            out.append(row)
        return out

    def poll(self) -> tuple[list[dict], float, bool]:
        """Positions due since the last poll, the data time 'now', and whether the hub must reset."""
        day, now = self.target()
        reset = False
        if self.data is None or day != self.day or (self.fed_until is not None and now < self.fed_until - 1):
            self._load(day)
            start = now - self.warmup_s
            self.cursor = int(np.searchsorted(self.ts, start, side="left"))
            reset = True
        end = int(np.searchsorted(self.ts, now, side="right"))
        rows = self._rows(self.cursor, end)
        self.cursor = end
        self.fed_until = now
        return rows, now, reset

    def describe(self) -> dict:
        return {"kind": "replay", "days": [f"{d:%Y-%m-%d}" for d in self.days], "speed": self.speed,
                "align_clock": self.align_clock, "day": None if self.day is None else f"{self.day:%Y-%m-%d}"}


class PollerSource:
    """Live positions from an ADS-B JSON feed (adsb.lol / readsb aircraft.json) via ``sources.live``."""

    kind = "live"

    def __init__(self, poller, cfg: Config, clock=time.time):
        self.poller = poller
        self.cfg = cfg
        self.clock = clock
        self.next_poll = 0.0
        self.last_error = None

    def poll(self) -> tuple[list[dict], float, bool]:
        wall = self.clock()
        if wall < self.next_poll:
            return [], wall, False
        self.next_poll = wall + float(self.poller.poll_seconds)
        try:
            rows = self.poller.fetch()
            self.last_error = None
        except Exception as exc:  # noqa: BLE001 - network errors must not kill the hub
            self.last_error = str(exc)
            log.warning("live poll failed: %s", exc)
            return [], wall, False
        if rows:
            df = filter_positions(pd.DataFrame(rows).assign(db_flags=lambda d: d.get("db_flags", 0)), self.cfg)
            rows = df.astype(object).where(df.notna(), None).to_dict("records")
        return rows, wall, False

    def describe(self) -> dict:
        return {"kind": "live", "url": getattr(self.poller, "url", None), "error": self.last_error}


class BusSource:
    """Positions from the ingest topic (Kafka/Redpanda), under the web server's own consumer group.

    In the docker-compose stack one ``ingest`` service polls the ADS-B API; the persisting
    ``processor`` and this web hub both consume its topic, so the API is polled once.
    """

    kind = "live"

    def __init__(self, bus, cfg: Config, topic: str | None = None, clock=time.time):
        self.bus = bus
        self.cfg = cfg
        self.topic = topic or cfg["kafka"]["positions_topic"]
        self.clock = clock

    def poll(self) -> tuple[list[dict], float, bool]:
        rows = self.bus.poll_batch([self.topic], max_messages=20_000, timeout=0.2)
        if rows:
            df = filter_positions(pd.DataFrame(rows).assign(db_flags=lambda d: d.get("db_flags", 0)), self.cfg)
            rows = df.astype(object).where(df.notna(), None).to_dict("records")
        return rows, self.clock(), False

    def describe(self) -> dict:
        return {"kind": "live", "url": f"kafka:{self.topic}"}


# ---------------------------------------------------------------------------- hub
class LiveHub:
    def __init__(self, cfg: Config, source, model_dir: str | Path | None = None, snapshot_s: float | None = None,
                 trail_s: float | None = None, max_nm: float | None = None, airports: pd.DataFrame | None = None,
                 metar_provider=None):
        w = cfg.get("web", {}) if hasattr(cfg, "get") else {}
        self.cfg = cfg
        self.ap = cfg.airport_obj
        self.source = source
        self.model_dir = Path(model_dir or cfg["model"]["dir"])
        self.snapshot_s = float(snapshot_s or w.get("snapshot_s", 2))
        self.trail_s = float(trail_s or w.get("trail_s", 300))
        self.max_nm = float(max_nm or w.get("max_dist_nm", 130))
        self.airports = airports
        # callable(ts) -> METAR row or None, for the model's weather inputs (see ml.features.MetarAt)
        self.metar_provider = metar_provider
        self.runways = [(str(r["ident"]), float(r["heading_true"])) for r in cfg["airport"]["runways"]]
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.started_wall = time.time()
        self.errors = 0
        self.epoch = 0
        self._reset_state()

    # ------------------------------------------------------------------ state
    def _reset_state(self) -> None:
        from ..ml.predict import Predictor
        from ..processing.kpi import load_refs

        self.epoch += 1

        self.bus = MemoryBus()
        self.store = MemoryStore()
        md = self.model_dir
        # replaying recorded days: use the model trained only on the earlier weeks, so later days are out-of-sample
        if getattr(self.source, "kind", "") == "replay" and (md / "eval" / "asma_model.joblib").exists():
            md = md / "eval"
        predictor = Predictor.maybe_load(md)
        refs = md / "asma_reference.json" if (md / "asma_reference.json").exists() else self.model_dir / "asma_reference.json"
        self.proc = StreamProcessor(self.cfg, self.store, bus=self.bus, predictor=predictor,
                                    asma_refs=load_refs(refs),
                                    airports=self.airports, metar_provider=self.metar_provider, store_positions=False)
        self.model_version = predictor.version if predictor else None
        self.ac: dict[str, dict] = {}
        self.trails: dict[str, deque] = defaultdict(deque)
        self.departed: dict[str, float] = {}
        self.holds: dict[str, dict] = {}
        self.preds: dict[str, dict] = {}          # flight_id -> prediction
        self.pred_by_icao: dict[str, str] = {}
        self.feed: deque = deque(maxlen=400)       # (n, item)
        self.feed_n = 0
        self.state: dict = {}
        self.now = 0.0
        self.seq = 0
        self.tick_msg: dict | None = None
        self.next_tick_wall = 0.0

    def _emit(self, item: dict) -> None:
        self.feed_n += 1
        item["n"] = self.feed_n
        self.feed.append(item)

    def _runway_for(self, track) -> str | None:
        if track is None:
            return None
        best = min(self.runways, key=lambda r: abs(float(angle_diff(track, r[1]))))
        return best[0] if abs(float(angle_diff(track, best[1]))) <= 30 else None

    # ------------------------------------------------------------------ positions
    def _update_aircraft(self, p: dict) -> None:
        icao = p["icao"]
        lat, lon = p.get("lat"), p.get("lon")
        if lat is None or lon is None:
            return
        d_km = float(haversine_km(lat, lon, self.ap.lat, self.ap.lon))
        alt = _num(p.get("alt_baro"))
        gs = _num(p.get("gs"))
        height = None if alt is None else alt - self.ap.elevation_ft
        ground = bool(p.get("on_ground")) or ((gs is not None and gs < 50) and (height is None or height < 300) and d_km < 8)
        st = self.ac.get(icao)
        ts = float(p["ts"])
        if st is not None and ts <= st["ts"]:
            return
        if st is None:
            st = self.ac[icao] = {"i": icao, "first": ts}
        prev_ground = st.get("g")
        cs = p.get("callsign") or st.get("c")
        st.update(ts=ts, lat=float(lat), lon=float(lon), alt=alt, gs=gs, trk=_num(p.get("track")),
                  vr=_num(p.get("vrate")), c=cs, t=p.get("typecode") or st.get("t"), g=ground, dist=d_km / KM_PER_NM,
                  sq=p.get("squawk"))
        if "a" not in st or st.get("a_cs") != cs:
            st["a"], st["a_cs"] = airline_of(cs), cs
        if prev_ground is not None and d_km < 8:
            if prev_ground and not ground:
                self.departed[icao] = ts
                self._emit({"kind": "takeoff", "c": cs, "i": icao, "t": st.get("t"), "s": ts,
                            "rw": self._runway_for(st.get("trk"))})
            elif ground and not prev_ground and d_km < 6:
                self.departed.pop(icao, None)
                self._emit({"kind": "landing", "c": cs, "i": icao, "t": st.get("t"), "s": ts,
                            "rw": self._runway_for(st.get("trk"))})
        tr = self.trails[icao]
        if not tr or ts - tr[-1][0] >= 8:
            tr.append([ts, round(float(lat), 4), round(float(lon), 4), None if alt is None else int(alt)])
        while tr and tr[0][0] < ts - self.trail_s:
            tr.popleft()

    def _phase(self, icao: str, st: dict, now: float) -> int:
        if st.get("g"):
            return GROUND
        if self.proc.holding_until.get(icao, 0) >= now:
            return HOLDING
        dep = self.departed.get(icao)
        if dep is not None and now - dep < 1800 and st["dist"] < 100:
            return DEPARTING
        if icao in self.proc.inbound:
            return ARRIVING
        alt, trk = st.get("alt"), st.get("trk")
        if st["dist"] < 60 and alt is not None and alt < 15000 and trk is not None:
            to_apt = float(bearing_deg(st["lat"], st["lon"], self.ap.lat, self.ap.lon))
            if abs(float(angle_diff(trk, to_apt))) < 60:
                return ARRIVING
            if (st.get("vr") or 0) > 300 and abs(float(angle_diff(trk, to_apt))) > 120:
                return DEPARTING
        return OTHER

    # ------------------------------------------------------------------ processor messages
    def _drain_bus(self) -> None:
        for m in self.bus.poll_batch(max_messages=100_000):
            kind = m.get("type")
            icao = m.get("icao")
            if kind == "hold_live":
                new = icao not in self.holds or self.holds[icao]["e"] < m["start_ts"] - 600
                prev = self.holds.get(icao)
                self.holds[icao] = {"i": icao, "c": m.get("callsign"), "s": prev["s"] if prev and not new else m["start_ts"],
                                    "e": m["end_ts"], "laps": int(m.get("laps") or 1),
                                    "alt": m.get("alt_ft"), "lat": _num(m.get("lat"), 4), "lon": _num(m.get("lon"), 4),
                                    "dist": m.get("dist_nm")}
                if new:
                    st = self.ac.get(icao, {})
                    self._emit({"kind": "hold_start", "c": m.get("callsign"), "i": icao, "t": st.get("t"),
                                "s": m["start_ts"], "alt": m.get("alt_ft"), "dist": m.get("dist_nm")})
            elif kind == "prediction":
                fid = m["flight_id"]
                st = self.ac.get(icao, {})
                pred = {"fid": fid, "i": icao, "c": m.get("callsign"), "a": airline_of(m.get("callsign")),
                        "t": st.get("t"), "ts": float(m["ts"]), "s": float(m["ts"]), "pred": _num(m.get("pred_asma_add_min"), 1),
                        "prob": _num(m.get("pred_hold_prob"), 2), "actual": None, "land": None,
                        # 80% range, expected holding minutes, fuel and CO2, top reasons (plain words)
                        "lo": _num(m.get("pred_p10_min"), 1), "hi": _num(m.get("pred_p90_min"), 1),
                        "hm": _num(m.get("pred_hold_min"), 1), "fuel": _num(m.get("pred_fuel_kg"), 0),
                        "co2": _num(m.get("pred_co2_kg"), 0), "why": [r["text"] for r in m.get("reasons") or []],
                        # next take-off from here: forecast time, chance within 6 h, minutes on the ground;
                        # "dep_act" is filled in when it takes off
                        "dep": _num(m.get("pred_next_takeoff_ts")), "dp": _num(m.get("pred_depart_prob"), 2),
                        "tm": _num(m.get("pred_turn_min"), 0), "dep_act": None}
                self.preds[fid] = pred
                self.pred_by_icao[icao] = fid
                self._emit({"kind": "prediction", **pred})
            elif kind == "flight":
                fid = m.get("flight_id")
                if fid in self.preds and m.get("asma100_add_s") is not None:
                    pred = self.preds[fid]
                    pred["actual"] = _num(m["asma100_add_s"] / 60.0, 1)
                    pred["land"] = _num(m.get("landing_ts"))
                    self._emit({"kind": "prediction_update", **pred})
                elif m.get("kind") == "departure" and m.get("takeoff_ts") is not None:
                    # the same airframe's next take-off after a forecast landing: score the turnaround
                    pred = self.preds.get(self.pred_by_icao.get(icao))
                    off = float(m["takeoff_ts"])
                    if (pred and pred.get("land") and pred.get("dep_act") is None
                            and 0 < off - pred["land"] <= TURN_MAX_S):
                        pred["dep_act"] = _num(off)
                        self._emit({"kind": "prediction_update", **pred})
            elif kind == "airport_state":
                self.state = {k: _num(v, 2) if isinstance(v, (int, float, np.floating)) else v for k, v in m.items()
                              if k != "type"}
            elif kind in FINAL_EVENTS:
                item = {"kind": kind, "c": m.get("callsign"), "i": icao, "t": m.get("typecode"),
                        "s": _num(m.get("start_ts")), "e": _num(m.get("end_ts")),
                        "min": _num((m.get("duration_s") or 0) / 60.0, 1), "alt": _num(m.get("alt_ft"), -2),
                        "dist": _num(m.get("dist_nm"), 1), "rw": m.get("runway"), "lat": _num(m.get("lat"), 4),
                        "lon": _num(m.get("lon"), 4)}
                d = m.get("details")
                if isinstance(d, str):
                    import json

                    try:
                        d = json.loads(d)
                    except ValueError:
                        d = {}
                d = d or {}
                if kind == "hold":
                    item.update(laps=d.get("n_laps"), path=d.get("path", []), fuel=_num(m.get("fuel_kg")))
                elif kind == "suspected_diversion":
                    item.update(to=d.get("diverted_to"), path=d.get("path", []))
                elif kind == "emergency_squawk":
                    item.update(squawk=d.get("squawk"))
                self._emit(item)

    # ------------------------------------------------------------------ ticks
    def _build_tick(self, now: float) -> dict:
        rows = []
        for icao, st in list(self.ac.items()):
            if now - st["ts"] > 90 or st["dist"] > self.max_nm:
                if now - st["ts"] > self.proc.timeout:
                    self.ac.pop(icao, None)
                    self.trails.pop(icao, None)
                    self.departed.pop(icao, None)
                continue
            ph = self._phase(icao, st, now)
            st["ph"] = ph
            rows.append([icao, st.get("c"), st.get("t"), round(st["lat"], 4), round(st["lon"], 4),
                         None if st.get("alt") is None else int(st["alt"]), st.get("trk"),
                         None if st.get("gs") is None else int(st["gs"]), ph,
                         None if st.get("vr") is None else int(st["vr"]), round(st["ts"] - now, 1)])
        for icao in [k for k, h in self.holds.items() if h["e"] < now - 900]:
            self.holds.pop(icao)
        holds = [h | {"active": self.proc.holding_until.get(h["i"], 0) >= now} for h in self.holds.values()]
        snap = self.proc.snapshot(now)
        recent = snap.pop("recent_add_min", None)
        state = {k: _num(v, 2) for k, v in snap.items() if k != "arr_runway"}
        state["arr_runway"] = snap.get("arr_runway")
        state["recent_add_min"] = _num(np.median(recent), 1) if recent else None
        state["shown"] = len(rows)
        return {"now": now, "seq": self.seq, "epoch": self.epoch, "ac": rows, "holds": holds, "state": state}

    def step(self) -> bool:
        """One loop: pull positions, feed the processor, maybe build a tick. Returns True if a tick was built."""
        rows, now, reset = self.source.poll()
        with self.lock:
            if reset:
                self._reset_state()
            if rows:
                rows.sort(key=lambda r: r["ts"])
                # feed in 5-second slices so processor time advances smoothly (matters for warm-up batches)
                start = 0
                for k in range(1, len(rows) + 1):
                    if k == len(rows) or rows[k]["ts"] - rows[start]["ts"] >= 5:
                        chunk = rows[start:k]
                        for p in chunk:
                            self._update_aircraft(p)
                        self.proc.on_positions(chunk)
                        self._drain_bus()
                        start = k
            self.now = max(self.now, now)
            self.proc.tick(self.now)
            self._drain_bus()
            wall = time.time()
            if reset or wall >= self.next_tick_wall:
                self.seq += 1
                self.tick_msg = self._build_tick(self.now)
                self.next_tick_wall = wall + self.snapshot_s
                return True
        return False

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:  # noqa: BLE001 - keep serving; log and back off
                self.errors += 1
                log.exception("live hub step failed")
                time.sleep(2)
            self._stop.wait(0.5)

    def start(self) -> "LiveHub":
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="live-hub", daemon=True)
            self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self.thread is not None:
            self.thread.join(timeout=5)

    # ------------------------------------------------------------------ views for the API
    def hello(self) -> dict:
        with self.lock:
            tick = self.tick_msg or self._build_tick(self.now)
            trails = {icao: list(tr) for icao, tr in self.trails.items() if icao in {r[0] for r in tick["ac"]}}
            return {
                "source": self.source.describe(), "model_version": self.model_version, "snapshot_s": self.snapshot_s,
                "trail_s": self.trail_s, "tick": tick, "trails": trails,
                "feed": [item for item in list(self.feed)[-80:]],
                "predictions": sorted(self.preds.values(), key=lambda p: p["ts"])[-60:],
                "feed_n": self.feed_n,
            }

    def feed_since(self, n: int) -> list[dict]:
        with self.lock:
            return [item for item in self.feed if item["n"] > n]

    def status(self) -> dict:
        with self.lock:
            return {"source": self.source.describe(), "now": self.now, "seq": self.seq, "aircraft": len(self.ac),
                    "holds": len(self.holds), "feed_n": self.feed_n, "errors": self.errors,
                    "counters": dict(self.proc.counters), "uptime_s": round(time.time() - self.started_wall)}
