"""Live stream processor.

Keeps a rolling buffer per aircraft and, as positions arrive:
* flags holding laps as they complete (``hold_live`` messages, "holding now" counts);
* scores arrivals the moment they cross the 100 NM ring inbound (if a model is trained);
* detects lift-offs and touchdowns for traffic counts;
* closes a flight after it has been on the ground for 3 minutes or out of coverage for
  ``flight_timeout_s``, then runs the exact batch analysis (``analyze_leg``) on it, so live
  and backfilled events share one definition;
* writes positions, flights, events, predictions and an airport-state snapshot to the store.

Time is driven by the data (position timestamps), which makes replaying history through
the processor behave exactly like live operation.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

import orjson
import pandas as pd

from ..config import Config
from ..geo import KM_PER_NM, angle_diff, bearing_deg, haversine_km
from ..ml.features import live_features
from ..sources.history import TRACE_COLUMNS
from .analyze import analyze_leg, results_to_frames, sector, wake_class
from .detect import detect_holds
from .kpi import apply_asma, unimpeded_for
from .tracks import is_excluded, prepare, split_legs

log = logging.getLogger(__name__)

POSITION_FLUSH_S = 5.0          # flush at most this often (wall clock)...
POSITION_FLUSH_MAX = 20_000     # ...or when this many positions are queued
GROUND_DWELL_CLOSE_S = 180.0


class StreamProcessor:
    def __init__(self, cfg: Config, store, bus=None, predictor=None, asma_refs: dict | None = None,
                 airports: pd.DataFrame | None = None, metar_provider=None, store_positions: bool = True):
        self.cfg = cfg
        self.ap = cfg.airport_obj
        self.store = store
        self.bus = bus
        self.predictor = predictor
        self.refs = asma_refs or {}
        self.airports = airports
        self.metar_provider = metar_provider
        self.store_positions = store_positions
        pc = cfg["processor"]
        self.timeout = float(pc["flight_timeout_s"])
        self.state_interval = float(pc["state_interval_s"])
        self.live_window = float(pc["live_window_s"])
        self.ring = float(cfg["prediction"]["ring_nm"])
        self.events_topic = cfg["kafka"]["events_topic"]
        self.callsign_ok = lambda cs: isinstance(cs, str) and len(cs) >= 4

        self.buffers: dict[str, list[dict]] = defaultdict(list)
        self.last_hold_check: dict[str, int] = {}
        self.lap_emitted_until: dict[str, float] = {}
        self.holding_until: dict[str, float] = {}
        self.landed_at: dict[str, float] = {}
        self.inbound: dict[str, float] = {}          # icao -> ring entry time (predicted arrivals)
        self.landings: deque = deque(maxlen=500)     # (ts, runway)
        self.recent_add: deque = deque(maxlen=500)   # (landing ts, additional ASMA minutes) of closed arrivals
        self.departures: deque = deque(maxlen=500)   # ts
        self.turning: dict[str, deque] = defaultdict(deque)   # icao -> (ts, |track change|) within live window
        self.pending_positions: list[dict] = []
        self.pending_predictions: list[dict] = []
        self.next_state = 0.0
        self.last_position_flush = 0.0
        self.now = 0.0
        self.counters = defaultdict(int)

    # ------------------------------------------------------------------ ingest
    def on_positions(self, batch: list[dict]) -> None:
        for p in batch:
            self._ingest(dict(p))
        self.tick()

    def _ingest(self, p: dict) -> None:
        icao = p["icao"]
        buf = self.buffers[icao]
        if buf and p["ts"] <= buf[-1]["ts"]:
            return
        d_km = float(haversine_km(p["lat"], p["lon"], self.ap.lat, self.ap.lon))
        p["dist_nm"] = d_km / KM_PER_NM
        alt = p.get("alt_baro")
        height = None if alt is None else float(alt) - self.ap.elevation_ft
        gs = p.get("gs")
        p["ground_like"] = bool(p.get("on_ground")) or (
            (gs is not None and gs < 50) and (height is None or height < 300) and d_km < 8
        )
        prev = buf[-1] if buf else None
        buf.append(p)
        self.now = max(self.now, float(p["ts"]))
        self.counters["positions"] += 1
        if self.store_positions and p["dist_nm"] <= 150:
            self.pending_positions.append({
                "ts": p["ts"], "icao": icao, "callsign": p.get("callsign"), "lat": p["lat"], "lon": p["lon"],
                "alt_ft": alt, "gs": gs, "track": p.get("track"), "vrate": p.get("vrate"),
                "on_ground": bool(p.get("on_ground")), "squawk": p.get("squawk"), "dist_nm": p["dist_nm"],
            })
        if prev is not None:
            if prev.get("ground_like") and not p["ground_like"] and d_km < 8:
                self.departures.append(float(p["ts"]))
            if p["ground_like"] and not prev.get("ground_like") and d_km < 6 and icao not in self.landed_at:
                self.landed_at[icao] = float(p["ts"])
                self.inbound.pop(icao, None)
            if prev["dist_nm"] > self.ring >= p["dist_nm"] and not p["ground_like"]:
                self._on_ring_entry(icao, p)
        # cheap pre-filter: only run the full detector when the aircraft has turned a lot lately
        turn = self.turning[icao]
        if prev is not None and p.get("track") is not None and prev.get("track") is not None and not p["ground_like"]:
            turn.append((float(p["ts"]), abs(float(angle_diff(p["track"], prev["track"])))))
        while turn and turn[0][0] < p["ts"] - self.live_window:
            turn.popleft()
        if (len(buf) - self.last_hold_check.get(icao, 0) >= 6
                and sum(d for _, d in turn) >= float(self.cfg["holding"]["min_turn_deg"])):
            self.last_hold_check[icao] = len(buf)
            self._live_hold_check(icao)

    # ------------------------------------------------------------------ live hold laps
    def _live_hold_check(self, icao: str) -> None:
        buf = self.buffers[icao]
        start = buf[-1]["ts"] - self.live_window
        rows = [r for r in buf if r["ts"] >= start]
        if len(rows) < 30 or rows[-1]["dist_nm"] > float(self.cfg["holding"]["max_dist_nm"]):
            return
        frame = prepare(pd.DataFrame(rows).reindex(columns=TRACE_COLUMNS), self.cfg)
        for h in detect_holds(frame, self.ap, self.cfg):
            if h.end_ts <= self.lap_emitted_until.get(icao, 0.0):
                continue
            self.lap_emitted_until[icao] = h.end_ts
            self.holding_until[icao] = h.end_ts + 300.0
            self.counters["hold_live"] += 1
            if self.bus is not None:
                self.bus.publish(self.events_topic, icao, {
                    "type": "hold_live", "icao": icao, "callsign": rows[-1].get("callsign"),
                    "start_ts": h.start_ts, "end_ts": h.end_ts, "laps": h.n_laps, "alt_ft": round(h.alt_mean_ft),
                    "lat": h.lat, "lon": h.lon, "dist_nm": round(h.dist_nm, 1),
                })

    # ------------------------------------------------------------------ predictions
    def _on_ring_entry(self, icao: str, p: dict) -> None:
        vrate = p.get("vrate")
        alt = p.get("alt_baro")
        descending = (vrate is not None and vrate <= -300) or (alt is not None and alt <= 24000)
        if not descending or not self.callsign_ok(p.get("callsign")):
            return
        self.inbound[icao] = float(p["ts"])
        if self.predictor is None:
            return
        brg = float(bearing_deg(self.ap.lat, self.ap.lon, p["lat"], p["lon"]))
        snap = self.snapshot(float(p["ts"]), exclude=icao)
        wake = wake_class(p.get("typecode"), p.get("category"))
        feats = live_features(snap, float(p["ts"]), sector(brg), wake,
                              self.metar_provider(float(p["ts"])) if self.metar_provider else None, self.cfg)
        typecode = p.get("typecode")
        pred = self.predictor.predict(feats, typecode=typecode)
        # when it will take off from here again: expected landing (unimpeded time + forecast) + turnaround
        unimp = unimpeded_for(self.refs[100], sector(brg), snap.get("arr_runway"), wake) if 100 in self.refs else None
        turn = self.predictor.predict_turnaround(pred["pred_asma_add_min"], float(p["ts"]), unimp, p.get("callsign"),
                                                 typecode, 1.0 if wake == "H" else 0.0,
                                                 self.cfg["airport"]["timezone"]) or {}
        first_ts = self.buffers[icao][0]["ts"]
        row = {
            "flight_id": f"{icao}-{int(first_ts)}", "icao": icao, "callsign": p.get("callsign"), "ts": p["ts"],
            "model_version": self.predictor.version, "pred_hold_min": pred["exp_hold_min"],
            "pred_hold_prob": pred["pred_hold_prob"], "pred_asma_add_min": pred["pred_asma_add_min"],
            "pred_p10_min": pred["p10"], "pred_p90_min": pred["p90"],
            "pred_fuel_kg": pred["exp_fuel_kg"], "pred_co2_kg": pred["exp_co2_kg"], "typecode": typecode,
            "reasons": orjson.dumps(pred["reasons"]).decode(),
            "pred_eta_ts": turn.get("eta_ts"), "pred_turn_min": turn.get("turn_min"),
            "pred_depart_prob": turn.get("depart_prob"), "pred_next_takeoff_ts": turn.get("next_takeoff_ts"),
            "features": orjson.dumps(feats, option=orjson.OPT_SERIALIZE_NUMPY).decode(),
        }
        self.pending_predictions.append(row)
        self.counters["predictions"] += 1
        if self.bus is not None:
            msg = {k: v for k, v in row.items() if k not in ("features", "reasons")}
            self.bus.publish(self.events_topic, icao, msg | {"type": "prediction", "reasons": pred["reasons"]})

    # ------------------------------------------------------------------ state
    def snapshot(self, now: float, exclude: str | None = None) -> dict:
        """Traffic counts at ``now``. ``exclude``: the arrival being forecast, which training leaves out of
        its own counts (features.py subtracts the flight itself), so the live inputs must too."""
        live = [buf[-1] for icao, buf in self.buffers.items() if buf and now - buf[-1]["ts"] <= 60 and icao != exclude]
        air = [p for p in live if not p["ground_like"]]
        recent_landings = [ts for ts, _ in self.landings if now - 3600 <= ts <= now]
        recent_landings += [ts for ts in self.landed_at.values() if now - 3600 <= ts <= now]
        runway = self.landings[-1][1] if self.landings else None
        recent = [v for ts, v in self.recent_add if now - 2700 <= ts <= now]
        return {
            "recent_add_min": float(pd.Series(recent).median()) if recent else None,
            "ts": now,
            "airborne_100nm": sum(1 for p in air if p["dist_nm"] <= 100),
            "airborne_40nm": sum(1 for p in air if p["dist_nm"] <= 40),
            "inbound_100nm": sum(1 for icao, t in self.inbound.items() if now - t <= 7200 and icao != exclude),
            "holding_now": sum(1 for t in self.holding_until.values() if t >= now),
            "arrivals_60m": len(set(recent_landings)),
            "departures_60m": sum(1 for ts in self.departures if now - 3600 <= ts <= now),
            "arr_runway": runway,
        }

    # ------------------------------------------------------------------ closing flights
    def _close(self, icao: str) -> None:
        rows = self.buffers.pop(icao, [])
        for d in (self.landed_at, self.last_hold_check, self.lap_emitted_until, self.inbound, self.turning):
            d.pop(icao, None)
        if len(rows) < int(self.cfg["segmentation"]["min_leg_points"]):
            return
        frame = prepare(pd.DataFrame(rows).reindex(columns=TRACE_COLUMNS), self.cfg)
        results = []
        for leg in split_legs(frame, self.cfg):
            if is_excluded(leg, self.cfg) or leg["dist_nm"].min() > 100:
                continue
            try:
                results.append(analyze_leg(leg, self.cfg, self.airports, "live"))
            except Exception:  # noqa: BLE001
                log.exception("analysis failed for %s", icao)
        if not results:
            return
        flights, events = results_to_frames(results)
        if self.refs:
            flights = apply_asma(flights, self.refs)
        self.store.write("flights", flights)
        self.store.write("events", events)
        self.counters["flights_closed"] += len(flights)
        for _, f in flights.iterrows():
            if pd.notna(f["landing_ts"]):
                self.landings.append((float(f["landing_ts"]), f["landing_runway"]))
                if pd.notna(f.get("asma100_add_s")):
                    self.recent_add.append((float(f["landing_ts"]), float(f["asma100_add_s"]) / 60.0))
        if self.bus is not None:
            for ev in events.to_dict("records"):
                self.bus.publish(self.events_topic, icao, ev)
            keep = ["flight_id", "icao", "callsign", "airline", "typecode", "kind", "landing_ts", "landing_runway",
                    "takeoff_ts", "takeoff_runway", "asma100_add_s", "n_holds", "hold_s", "n_go_arounds", "diverted_to"]
            for fl in flights[keep].to_dict("records"):
                self.bus.publish(self.events_topic, icao, {k: (None if isinstance(v, float) and v != v else v)
                                                           for k, v in fl.items()} | {"type": "flight"})

    def tick(self, now: float | None = None) -> None:
        now = self.now if now is None else now
        for icao in list(self.buffers):
            buf = self.buffers[icao]
            if not buf:
                continue
            landed = self.landed_at.get(icao)
            if now - buf[-1]["ts"] > self.timeout or (landed is not None and now - landed >= GROUND_DWELL_CLOSE_S):
                self._close(icao)
        for icao in [k for k, t in self.holding_until.items() if t < now - 3600]:
            self.holding_until.pop(icao, None)
        if now >= self.next_state:
            snap = self.snapshot(now)
            snap.pop("recent_add_min", None)
            self.store.write("airport_state", pd.DataFrame([snap]))
            if self.bus is not None:
                self.bus.publish(self.events_topic, "state", snap | {"type": "airport_state"})
            self.next_state = now + self.state_interval
        wall = time.monotonic()
        if wall - self.last_position_flush >= POSITION_FLUSH_S or len(self.pending_positions) >= POSITION_FLUSH_MAX:
            self.flush()
            self.last_position_flush = wall

    def flush(self) -> None:
        if self.pending_positions:
            self.store.write("positions", pd.DataFrame(self.pending_positions))
            self.pending_positions = []
        if self.pending_predictions:
            self.store.write("predictions", pd.DataFrame(self.pending_predictions))
            self.pending_predictions = []

    def close_all(self) -> None:
        for icao in list(self.buffers):
            self._close(icao)
        self.flush()
