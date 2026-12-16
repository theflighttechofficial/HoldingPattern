// Browser-side live engine for the "Connect live" button on static hosting (Vercel).
// It takes the snapshots that /api/live returns and does, in the browser, what the server's LiveHub does:
// flight phase, landings and take-offs with their runway, holding patterns (a turn of at least 340° inside
// 12 minutes in a compact area, as in processing/detect.py), go-arounds and emergency squawks. It emits the
// same tick and feed messages as the server, so the page renders both the same way.
//
// With one airport (the original Chennai set-up) everything is measured against that airport. With a list of
// airports (the India explorer), each position is attributed to the nearest airport, so holds, landings and
// arrivals are tracked for every airport the snapshots cover. snapshot() condenses what was seen into the
// static store format (store.js), which is how live sessions refresh the static data.
//
// With a forecaster (predict.js, the exported model), the engine also forecasts every arrival to the home airport
// the moment it crosses 100 NM inbound, as the server's stream processor does, and scores the forecast once the
// aircraft lands (additional ASMA time, with the same unimpeded references as the Python pipeline). The forecast
// also says when the aircraft will take off from the home airport again (turnaround), scored at that take-off.

import { PH, distNm, bearing } from './timeline.js';
import { liveFeatures, unimpededFor } from './predict.js';

const TRAIL_KEEP_S = 1500;      // per-aircraft history kept for detection and trails
const HOLD_WINDOW_S = 720;      // 12 minutes
const HOLD_TURN_DEG = 340;
const HOLD_BOX_KM = 32;
const HOLD_CLOSURE_KM = 9;
const HOLD_ACTIVE_S = 300;      // still "holding" for 5 minutes after the last full turn
const HOLD_RANGE_NM = 80;       // holds further than this from every airport are not attributed
const MAX_GAP_S = 30;           // a gap longer than this breaks heading continuity
const ARR_RANGE_NM = 100;
const R_KM = 6371.0088;
const SECTORS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
const TURN_MAX_S = 6 * 3600;   // a take-off more than 6 h after landing is not paired (ml/turnaround.py)
const RING_NM = 100;            // forecasts are made when an arrival crosses this ring (config prediction.ring_nm)
const INBOUND_KEEP_S = 7200;    // an inbound arrival not seen landing is dropped after 2 hours (stream.py)
const WARMUP_S = 3600;          // inputs that count the last hour are incomplete before a session is an hour old
// processing/analyze.py sector(): 45° sectors centred on north
const pySector = brg => SECTORS[Math.floor((((brg + 22.5) % 360) + 360) % 360 / 45)];

function km(a, b) {
  const r = Math.PI / 180;
  const h = Math.sin(((b.lat - a.lat) * r) / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(((b.lon - a.lon) * r) / 2) ** 2;
  return 2 * R_KM * Math.asin(Math.min(1, Math.sqrt(h)));
}
const angDiff = (a, b) => Math.abs(((b - a + 540) % 360) - 180);
export const sectorOf = brg => SECTORS[Math.round(brg / 45) % 8];

/** Runway ends with their headings, from [{name: "07/25", a: [lat, lon], b: [lat, lon]}]. */
export function runwayHeadings(runways) {
  const out = [];
  for (const r of runways || []) {
    const [x, y] = String(r.name).split('/');
    out.push({ ident: x, heading: bearing(r.a[0], r.a[1], r.b[0], r.b[1]) });
    if (y) out.push({ ident: y, heading: bearing(r.b[0], r.b[1], r.a[0], r.a[1]) });
  }
  return out;
}

function decimate(pts, n) {
  if (pts.length <= n) return pts;
  const out = [];
  const step = (pts.length - 1) / (n - 1);
  for (let k = 0; k < n; k++) out.push(pts[Math.round(k * step)]);
  return out;
}

export class LiveEngine {
  /**
   * @param airport  the airport the page is centred on ({lat, lon, elevation_ft, iata, icao?})
   * @param runways  its runway ends [{ident, heading}]
   * @param opts.airports  optional list of airports ({icao, iata, lat, lon, elevation_ft, runways: [{name, a, b}]})
   * @param opts.maxGap    longest gap (s) between positions that still counts as one continuous turn
   */
  constructor(airport, runways, opts = {}) {
    const main = { ...airport, icao: airport.icao || airport.iata || 'APT', rws: runways };
    this.multi = Array.isArray(opts.airports) && opts.airports.length > 0;
    this.apts = this.multi
      ? opts.airports.map(a => ({ ...a, rws: a.rws || runwayHeadings(a.runways) }))
      : [main];
    if (this.multi && !this.apts.some(a => a.icao === main.icao)) this.apts.push(main);
    this.byIcao = new Map(this.apts.map(a => [a.icao, a]));
    // an India sweep revisits each area every 30-60 s, so allow longer gaps between positions there
    this.maxGap = opts.maxGap || (this.multi ? 60 : MAX_GAP_S);
    this.apt = main;
    this.focus = main.icao;
    this.ac = new Map();
    this.landings = [];   // [ts, runway, callsign, icao]
    this.takeoffs = [];
    this.closedHolds = [];
    this.routes = [];     // completed arrivals: trail into the airport
    this.feedN = 0;
    this.seq = 0;
    this.started = null;
    this.source = null;
    this.home = main;     // the airport the forecast model was trained for
    this.fc = null;       // Forecaster (predict.js)
    this.inbound = new Map();   // icao -> time it crossed 100 NM inbound
    this.recentAdd = [];        // [landing ts, additional ASMA minutes] of forecast arrivals that landed
    this.preds = new Map();     // fid -> forecast
    this.landedFc = new Map();  // icao -> fid of its forecast landing at home, until it takes off again (turnaround)
    this.seeded = false;
  }

  /** Forecast arrivals to the home airport. metarAt(ts) returns the decoded METAR in force at ts, or null. */
  setForecaster(fc, metarAt) { this.fc = fc; this.metarAt = metarAt || (() => null); }

  setFocus(icao) { if (this.byIcao.has(icao)) { this.focus = icao; this.apt = this.byIcao.get(icao); } }

  nearest(lat, lon) {
    if (!this.multi) return { apt: this.apt, dKm: km({ lat, lon }, this.apt) };
    let best = null, bd = Infinity;
    const cl = Math.cos(lat * Math.PI / 180);
    for (const a of this.apts) {
      const dx = (a.lon - lon) * cl, dy = a.lat - lat;
      const d = dx * dx + dy * dy;
      if (d < bd) { bd = d; best = a; }
    }
    return { apt: best, dKm: km({ lat, lon }, best) };
  }

  runwayFor(apt, trk) {
    if (trk == null) return null;
    let best = null, bd = 31;
    for (const r of apt.rws || []) { const d = angDiff(trk, r.heading); if (d < bd) { bd = d; best = r.ident; } }
    return best;
  }

  emit(out, item) { this.feedN += 1; item.n = this.feedN; out.push(item); }

  /** Feed one /api/live snapshot (a whole area or one tile of a sweep). Returns {tick, feed}. */
  ingest(snap) {
    const now = snap.now;
    if (this.started == null) this.started = now;
    this.source = snap.source;
    const feed = [];
    for (const r of snap.ac) {
      const [i, c, t, lat, lon, alt, g, gs, trk, vr, sq, seen] = r;
      const ts = now - (seen || 0);
      let st = this.ac.get(i);
      if (!st) { st = { i, pts: [], hold: null, app: null, departedAt: null, sqSince: null, sqDone: false }; this.ac.set(i, st); }
      if (st.last && ts <= st.last.ts) continue;
      const { apt, dKm } = this.nearest(lat, lon);
      const height = alt == null ? null : alt - (apt.elevation_ft || 0);
      const ground = !!g || (gs != null && gs < 50 && (height == null || height < 300) && dKm < 8);
      const dh = this.multi ? km({ lat, lon }, this.home) / 1.852 : dKm / 1.852;
      const p = { ts, lat, lon, alt, gs, trk, vr, ground, dist: dKm / 1.852, h: height, ap: apt.icao, dh };
      st.c = c || st.c; st.t = t || st.t;
      const prev = st.last;
      if (prev && dKm < 8 && ts - prev.ts < 180) {
        if (prev.ground && !ground) {
          st.departedAt = ts; st.app = null; st.depApt = apt.icao;
          const item = { kind: 'takeoff', c: st.c, i, t: st.t, s: ts, rw: this.runwayFor(apt, trk ?? prev.trk), apt: apt.icao };
          this.takeoffs.push([ts, item.rw, st.c, apt.icao]); this.emit(feed, item);
          if (apt.icao === this.home.icao) this.scoreTakeoff(i, ts, feed);
        } else if (!prev.ground && ground && dKm < 6) {
          st.departedAt = null; st.app = null;
          const item = { kind: 'landing', c: st.c, i, t: st.t, s: ts, rw: this.runwayFor(apt, prev.trk ?? trk), apt: apt.icao };
          this.landings.push([ts, item.rw, st.c, apt.icao]); this.emit(feed, item);
          this.keepRoute(st, apt, item.rw, ts);
          if (apt.icao === this.home.icao) this.scoreLanding(st, ts, item.rw, feed);
        }
      }
      if (prev && prev.dh > RING_NM && p.dh <= RING_NM && !ground) this.onRingEntry(st, p, feed);
      st.pts.push(p); st.last = p;
      while (st.pts.length && st.pts[0].ts < ts - TRAIL_KEEP_S) st.pts.shift();
      this.detectHold(st, feed);
      this.detectGoAround(st, p, apt, feed);
      this.detectSquawk(st, sq, ts, feed);
    }
    // holds that ended: no full turn for 5 minutes
    for (const st of this.ac.values()) {
      if (st.hold && !st.hold.closed && now - st.hold.end > HOLD_ACTIVE_S) {
        st.hold.closed = true;
        const h = st.hold;
        const item = { kind: 'hold', c: st.c, i: st.i, t: st.t, s: h.start, e: h.end, min: Math.round((h.end - h.start) / 6) / 10,
          laps: Math.max(1, Math.round(h.turn / 360)), alt: h.alt, dist: h.dist, path: h.path, apt: h.apt, lat: h.lat, lon: h.lon };
        this.emit(feed, item);
        this.closedHolds.push({ ...item, path: decimate(h.path, 80) });
        if (this.closedHolds.length > 300) this.closedHolds.shift();
      }
    }
    if (!this.seeded) this.seedInbound(now);
    for (const [i, t] of this.inbound) if (now - t > INBOUND_KEEP_S) this.inbound.delete(i);
    this.recentAdd = this.recentAdd.filter(r => r[0] > now - 3600);
    // forget aircraft not seen for 15 minutes
    for (const [i, st] of this.ac) if (now - st.last.ts > 900) this.ac.delete(i);
    this.landings = this.landings.filter(l => l[0] > now - 3600);
    this.takeoffs = this.takeoffs.filter(l => l[0] > now - 3600);
    this.seq += 1;
    return { tick: this.tick(now), feed };
  }

  // ------------------------------------------------------------------ forecasts (processing/stream.py)

  /** At the first snapshot, arrivals already inside 100 NM count as inbound (their crossing was not seen). */
  seedInbound(now) {
    this.seeded = true;
    for (const st of this.ac.values()) {
      const p = st.last;
      if (p && !p.ground && p.dh <= RING_NM && this.phase(st, now) === PH.ARR) this.inbound.set(st.i, p.ts);
    }
  }

  /** Inputs counted at ts, leaving out the arrival being forecast (training leaves the flight itself out). */
  homeState(ts, exclude) {
    let air100 = 0, air40 = 0, holding = 0;
    for (const st of this.ac.values()) {
      const p = st.last;
      if (st.i === exclude || ts - p.ts > 60 || p.ground) continue;
      if (p.dh <= 100) air100 += 1;
      if (p.dh <= 40) air40 += 1;
      if (st.hold && !st.hold.closed && ts - st.hold.end <= HOLD_ACTIVE_S && st.hold.apt === this.home.icao) holding += 1;
    }
    const home = this.home.icao;
    const lands = this.landings.filter(l => l[3] === home && l[0] > ts - 3600 && l[0] <= ts);
    const recent = this.recentAdd.filter(r => r[0] > ts - (this.fc?.m.recent_window_s || 2700) && r[0] <= ts).map(r => r[1]).sort((a, b) => a - b);
    const mid = recent.length >> 1;
    const lastLanding = this.landings.filter(l => l[3] === home).pop();
    return {
      airborne_100nm: air100, airborne_40nm: air40, holding_now: holding,
      inbound_100nm: [...this.inbound].filter(([i, t]) => i !== exclude && ts - t <= INBOUND_KEEP_S).length,
      arrivals_60m: lands.length,
      departures_60m: this.takeoffs.filter(l => l[3] === home && l[0] > ts - 3600 && l[0] <= ts).length,
      recent_add_min: recent.length ? (recent.length % 2 ? recent[mid] : (recent[mid - 1] + recent[mid]) / 2) : null,
      arr_runway: lastLanding ? lastLanding[1] : null,
    };
  }

  onRingEntry(st, p, feed) {
    const descending = (p.vr != null && p.vr <= -300) || (p.alt != null && p.alt <= 24000);
    if (!descending || !st.c || st.c.length < 4) return;
    this.inbound.set(st.i, p.ts);
    const sector = pySector(bearing(this.home.lat, this.home.lon, p.lat, p.lon));
    const wake = this.fc ? this.fc.wake(st.t) : 'M';
    st.entry = { ts: p.ts, sector, wake, fid: `${st.i}-${Math.round(p.ts)}` };
    if (!this.fc) return;
    const snap = this.homeState(p.ts, st.i);
    const feats = liveFeatures(this.fc.m, snap, p.ts, sector, wake, this.metarAt(p.ts));
    const f = this.fc.predict(feats, st.t);
    // next take-off from home: expected landing (unimpeded time for the runway in use + forecast) + turnaround
    const unimp = unimpededFor(this.fc.m.asma_ref, sector, snap.arr_runway, wake);
    const turn = this.fc.turnaround(f.p50, p.ts, unimp, st.c, st.t, wake === 'H' ? 1 : 0);
    const r = (v, d) => (v == null || Number.isNaN(v) ? null : Math.round(v * 10 ** d) / 10 ** d);
    const item = { kind: 'prediction', fid: st.entry.fid, i: st.i, c: st.c, a: null, t: st.t, ts: p.ts, s: p.ts,
      pred: r(f.p50, 1), prob: r(f.hold_prob, 2), lo: r(f.p10, 1), hi: r(f.p90, 1), hm: r(f.exp_hold_min, 1),
      fuel: r(f.exp_fuel_kg, 0), co2: r(f.exp_co2_kg, 0), why: f.reasons.map(x => x.text), actual: null, land: null,
      warm: p.ts - this.started < WARMUP_S, wx: feats.wind_kt != null && !Number.isNaN(feats.wind_kt),
      dep: turn ? r(turn.next_takeoff_ts, 0) : null, dp: turn ? r(turn.depart_prob, 2) : null,
      tm: turn ? r(turn.turn_min, 0) : null, dep_act: null };
    this.preds.set(item.fid, item);
    this.emit(feed, item);
  }

  /** Additional ASMA time of a forecast arrival that just landed at home; feeds "recent delays" and the score. */
  scoreLanding(st, ts, runway, feed) {
    this.inbound.delete(st.i);
    const e = st.entry;
    st.entry = null;
    if (!e) return;
    const unimp = unimpededFor(this.fc?.m.asma_ref, e.sector, runway, e.wake);
    if (unimp == null) return;
    const add = (ts - e.ts - unimp) / 60;
    this.recentAdd.push([ts, add]);
    const pred = this.preds.get(e.fid);
    if (pred) {
      pred.actual = Math.round(add * 10) / 10; pred.land = ts;
      this.landedFc.set(st.i, e.fid);
      this.emit(feed, { ...pred, kind: 'prediction_update' });
    }
  }

  /** The same airframe takes off from home after a forecast landing: the actual next take-off (turnaround). */
  scoreTakeoff(icao, ts, feed) {
    const fid = this.landedFc.get(icao);
    if (!fid) return;
    this.landedFc.delete(icao);
    const pred = this.preds.get(fid);
    if (!pred || !pred.land || ts <= pred.land || ts - pred.land > TURN_MAX_S) return;
    pred.dep_act = ts;
    this.emit(feed, { ...pred, kind: 'prediction_update' });
  }

  keepRoute(st, apt, rw, ts) {
    if (!this.multi) return;
    const pts = st.pts.filter(p => !p.ground).map(p => [Math.round(p.lat * 1e4) / 1e4, Math.round(p.lon * 1e4) / 1e4, p.alt == null ? null : Math.round(p.alt / 100) * 100]);
    if (pts.length < 4) return;
    const far = st.pts.find(p => !p.ground) || st.pts[0];
    const brg = bearing(apt.lat, apt.lon, far.lat, far.lon);
    this.routes.push({ apt: apt.icao, c: st.c, t: st.t, ts, rw, sector: sectorOf(brg), from_nm: Math.round(far.dist), pts: decimate(pts, 60) });
    if (this.routes.length > 400) this.routes.shift();
  }

  detectHold(st, feed) {
    const pts = st.pts;
    const j = pts.length - 1;
    const pj = pts[j];
    if (pj.ground || pj.trk == null || pj.dist > HOLD_RANGE_NM || (pj.alt != null && pj.alt < 1500)) return;
    // walk back over continuous airborne points inside the window, unwrapping the track
    let turn = 0, k = j, best = -1, minLat = pj.lat, maxLat = pj.lat, minLon = pj.lon, maxLon = pj.lon;
    while (k > 0) {
      const a = pts[k - 1], b = pts[k];
      if (a.ground || a.trk == null || b.ts - a.ts > this.maxGap || pj.ts - a.ts > HOLD_WINDOW_S) break;
      turn += ((b.trk - a.trk + 540) % 360) - 180;
      minLat = Math.min(minLat, a.lat); maxLat = Math.max(maxLat, a.lat); minLon = Math.min(minLon, a.lon); maxLon = Math.max(maxLon, a.lon);
      k -= 1;
      if (Math.abs(turn) >= HOLD_TURN_DEG) { best = k; break; }
    }
    if (best < 0) return;
    const boxKm = Math.max(km({ lat: minLat, lon: minLon }, { lat: maxLat, lon: minLon }), km({ lat: minLat, lon: minLon }, { lat: minLat, lon: maxLon }));
    if (boxKm > HOLD_BOX_KM || km(pts[best], pj) > HOLD_CLOSURE_KM) return;
    const start = pts[best].ts;
    if (!st.hold || st.hold.closed || st.hold.end < start - 600) {
      const alts = pts.slice(best).map(p => p.alt).filter(a => a != null).sort((x, y) => x - y);
      st.hold = { start, end: pj.ts, turn: Math.abs(turn), alt: alts.length ? Math.round(alts[alts.length >> 1] / 100) * 100 : null,
        dist: Math.round(pj.dist * 10) / 10, lat: pj.lat, lon: pj.lon, path: pts.slice(best).map(p => [p.lat, p.lon]), lastTs: pj.ts,
        closed: false, apt: pj.ap };
      this.emit(feed, { kind: 'hold_start', c: st.c, i: st.i, t: st.t, s: start, alt: st.hold.alt, dist: st.hold.dist, apt: pj.ap, lat: pj.lat, lon: pj.lon });
    } else {
      const h = st.hold;
      const prev = pts[j - 1];
      if (prev && pj.ts > h.lastTs) h.turn += Math.abs(((pj.trk - prev.trk + 540) % 360) - 180);
      h.end = pj.ts; h.lastTs = pj.ts; h.lat = pj.lat; h.lon = pj.lon; h.dist = Math.round(pj.dist * 10) / 10;
      h.path.push([pj.lat, pj.lon]);
      if (h.path.length > 600) h.path.shift();
    }
  }

  detectGoAround(st, p, apt, feed) {
    if (p.ground) { st.app = null; return; }
    if (p.h == null) return;
    const recentlyDeparted = st.departedAt != null && p.ts - st.departedAt < 900;
    if (!recentlyDeparted && p.dist <= 6 && p.h < 1200 && (p.gs == null || p.gs < 200)) {
      if (!st.app || st.app.apt !== apt.icao) {
        // only a real approach: seen at least 800 ft higher within the last 5 minutes, closer now than then
        const earlier = st.pts.find(q => q.ts >= p.ts - 300 && q.h != null && q.h >= p.h + 800 && q.dist > p.dist);
        if (earlier) st.app = { minH: p.h, at: p.ts, lat: p.lat, lon: p.lon, trk: p.trk, done: false, apt: apt.icao };
      } else if (!st.app.done && p.h < st.app.minH) Object.assign(st.app, { minH: p.h, at: p.ts, lat: p.lat, lon: p.lon, trk: p.trk });
    }
    if (st.app && !st.app.done && p.h > st.app.minH + 700 && (p.vr == null || p.vr > 300)) {
      st.app.done = true;
      const a = this.byIcao.get(st.app.apt) || apt;
      this.emit(feed, { kind: 'go_around', c: st.c, i: st.i, t: st.t, s: st.app.at, rw: this.runwayFor(a, st.app.trk),
        lat: st.app.lat, lon: st.app.lon, apt: a.icao });
    }
    if (st.app && p.dist > 12) st.app = null;
  }

  detectSquawk(st, sq, ts, feed) {
    if (sq === '7500' || sq === '7600' || sq === '7700') {
      if (st.sqSince == null) st.sqSince = ts;
      if (!st.sqDone && ts - st.sqSince >= 30) {
        st.sqDone = true;
        this.emit(feed, { kind: 'emergency_squawk', c: st.c, i: st.i, t: st.t, s: st.sqSince, squawk: sq, apt: st.last.ap });
      }
    } else st.sqSince = null;
  }

  phase(st, now) {
    const p = st.last;
    if (p.ground) return PH.GROUND;
    if (st.hold && !st.hold.closed && now - st.hold.end <= HOLD_ACTIVE_S) return PH.HOLD;
    if (st.departedAt != null && now - st.departedAt < 1800 && p.dist < ARR_RANGE_NM) return PH.DEP;
    if (p.trk != null && p.dist < ARR_RANGE_NM) {
      const a = this.byIcao.get(p.ap) || this.apt;
      const off = angDiff(p.trk, bearing(p.lat, p.lon, a.lat, a.lon));
      const alt = p.alt ?? 0;
      if (off < 60 && (alt < 20000 || (alt < 32000 && (p.vr ?? 0) < -300))) return PH.ARR;
      if (off > 120 && (p.vr ?? 0) > 500 && alt < 20000 && p.dist < 60) return PH.DEP;
    }
    return PH.OTHER;
  }

  tick(now) {
    const rows = [], holds = [], per = {};
    const stat = icao => (per[icao] ||= { air: 0, arr: 0, dep: 0, hold: 0 });
    let air100 = 0, air40 = 0, holding = 0;
    const stale = this.multi ? 150 : 90;
    for (const st of this.ac.values()) {
      const p = st.last;
      if (now - p.ts > stale || (!this.multi && p.dist > 130)) continue;
      const ph = this.phase(st, now);
      const near = p.dist <= ARR_RANGE_NM ? p.ap : null;
      if (ph !== PH.GROUND && near) {
        const s = stat(near);
        s.air += 1;
        if (ph === PH.ARR) s.arr += 1; else if (ph === PH.DEP) s.dep += 1;
        if (near === this.focus) { air100 += 1; if (p.dist <= 40) air40 += 1; }
      }
      rows.push([st.i, st.c || null, st.t || null, p.lat, p.lon, p.alt == null ? null : Math.round(p.alt), p.trk,
        p.gs == null ? null : Math.round(p.gs), ph, p.vr == null ? null : Math.round(p.vr), Math.round((p.ts - now) * 10) / 10,
        near, Math.round(p.dist * 10) / 10]);
      if (st.hold && !st.hold.closed) {
        const active = now - st.hold.end <= HOLD_ACTIVE_S;
        if (active) { stat(st.hold.apt).hold += 1; if (st.hold.apt === this.focus) holding += 1; }
        holds.push({ i: st.i, c: st.c, t: st.t, s: st.hold.start, e: st.hold.end, laps: Math.max(1, Math.round(st.hold.turn / 360)),
          alt: st.hold.alt, lat: st.hold.lat, lon: st.hold.lon, dist: st.hold.dist, active, apt: st.hold.apt, path: st.hold.path });
      }
    }
    const lf = this.landings.filter(l => l[3] === this.focus), tf = this.takeoffs.filter(l => l[3] === this.focus);
    for (const l of this.landings) { const s = stat(l[3]); s.l60 = (s.l60 || 0) + 1; s.rw = l[1] || s.rw; }
    for (const l of this.takeoffs) { const s = stat(l[3]); s.t60 = (s.t60 || 0) + 1; }
    const last = lf[lf.length - 1];
    return {
      now, seq: this.seq, epoch: 1, ac: rows, holds, airports: per,
      state: { airborne_100nm: air100, airborne_40nm: air40, holding_now: holding,
        arrivals_60m: lf.length, departures_60m: tf.length, arr_runway: last ? last[1] : null,
        recent_add_min: null, session_min: Math.round((now - this.started) / 60) },
    };
  }

  /** What this session has seen, per airport, in the static store format (see store.js). */
  snapshot(now) {
    const airports = {};
    const A = icao => (airports[icao] ||= { seen: now, air: 0, arr: 0, dep: 0, holding: 0, rw: null, types: {}, airlines: {},
      inbound: [], departing: [], holds: [], routes: [] });
    const t = this.tick(now);
    for (const r of t.ac) {
      const [i, c, ty, lat, lon, alt, trk, gs, ph, , , near, dist] = r;
      if (!near || ph === PH.GROUND) continue;
      const a = A(near);
      a.air += 1;
      if (ty) a.types[ty] = (a.types[ty] || 0) + 1;
      if (c) a.airlines[c.slice(0, 3)] = (a.airlines[c.slice(0, 3)] || 0) + 1;
      const ap = this.byIcao.get(near);
      const row = { c, t: ty, alt, gs, dist, brg: ap ? Math.round(bearing(ap.lat, ap.lon, lat, lon)) : null, i };
      if (ph === PH.ARR || ph === PH.HOLD) { a.arr += 1; a.inbound.push(row); }
      if (ph === PH.DEP) { a.dep += 1; a.departing.push(row); }
      if (ph === PH.HOLD) a.holding += 1;
    }
    for (const [icao, s] of Object.entries(t.airports)) if (s.rw) A(icao).rw = s.rw;
    const holdKey = h => `${h.c}|${Math.round(h.s / 60)}`;
    const holds = [...this.closedHolds, ...t.holds.map(h => ({ ...h, min: Math.round((h.e - h.s) / 6) / 10, path: decimate(h.path || [], 80), live: true }))];
    const seenH = new Set();
    for (const h of holds) {
      if (!h.apt || seenH.has(holdKey(h))) continue;
      seenH.add(holdKey(h));
      A(h.apt).holds.push({ c: h.c, t: h.t, s: h.s, e: h.e, min: h.min, laps: h.laps, alt: h.alt, dist: h.dist, lat: h.lat, lon: h.lon,
        path: (h.path || []).map(p => [Math.round(p[0] * 1e4) / 1e4, Math.round(p[1] * 1e4) / 1e4]) });
    }
    for (const r of this.routes) A(r.apt).routes.push(r);
    for (const a of Object.values(airports)) {
      a.inbound.sort((x, y) => x.dist - y.dist); a.inbound = a.inbound.slice(0, 20);
      a.departing.sort((x, y) => x.dist - y.dist); a.departing = a.departing.slice(0, 20);
    }
    return { version: 1, generated: now, source: this.source, session_s: Math.round(now - (this.started ?? now)), airports };
  }
}

export { distNm };
