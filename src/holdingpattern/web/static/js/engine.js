// Browser-side live engine for the "Connect live" button on static hosting (Vercel).
// It takes the snapshots that /api/live returns every few seconds and does, in the browser, what the server's
// LiveHub does: flight phase, landings and take-offs with their runway, holding patterns (a turn of at least 340°
// inside 12 minutes in a compact area, as in processing/detect.py), go-arounds and emergency squawks. It emits
// the same tick and feed messages as the server, so the page renders both the same way.

import { PH, distNm, bearing } from './timeline.js';

const TRAIL_KEEP_S = 1500;      // per-aircraft history kept for detection and trails
const HOLD_WINDOW_S = 720;      // 12 minutes
const HOLD_TURN_DEG = 340;
const HOLD_BOX_KM = 32;
const HOLD_CLOSURE_KM = 9;
const HOLD_ACTIVE_S = 300;      // still "holding" for 5 minutes after the last full turn
const MAX_GAP_S = 30;           // a gap longer than this breaks heading continuity
const R_KM = 6371.0088;

function km(a, b) {
  const r = Math.PI / 180;
  const h = Math.sin(((b.lat - a.lat) * r) / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(((b.lon - a.lon) * r) / 2) ** 2;
  return 2 * R_KM * Math.asin(Math.min(1, Math.sqrt(h)));
}
const angDiff = (a, b) => Math.abs(((b - a + 540) % 360) - 180);

export class LiveEngine {
  constructor(airport, runways) {
    this.apt = airport;
    this.runways = runways; // [{ident, heading}]
    this.ac = new Map();
    this.landings = [];
    this.takeoffs = [];
    this.feedN = 0;
    this.seq = 0;
    this.started = null;
    this.source = null;
  }

  runwayFor(trk) {
    if (trk == null) return null;
    let best = null, bd = 31;
    for (const r of this.runways) { const d = angDiff(trk, r.heading); if (d < bd) { bd = d; best = r.ident; } }
    return best;
  }

  emit(out, item) { this.feedN += 1; item.n = this.feedN; out.push(item); }

  /** Feed one /api/live snapshot. Returns {tick, feed} in the server's message format. */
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
      const dKm = km({ lat, lon }, this.apt);
      const height = alt == null ? null : alt - this.apt.elevation_ft;
      const ground = !!g || (gs != null && gs < 50 && (height == null || height < 300) && dKm < 8);
      const p = { ts, lat, lon, alt, gs, trk, vr, ground, dist: dKm / 1.852, h: height };
      st.c = c || st.c; st.t = t || st.t;
      const prev = st.last;
      if (prev && dKm < 8 && ts - prev.ts < 180) {
        if (prev.ground && !ground) {
          st.departedAt = ts; st.app = null;
          const item = { kind: 'takeoff', c: st.c, i, t: st.t, s: ts, rw: this.runwayFor(trk ?? prev.trk) };
          this.takeoffs.push([ts, item.rw, st.c]); this.emit(feed, item);
        } else if (!prev.ground && ground && dKm < 6) {
          st.departedAt = null; st.app = null;
          const item = { kind: 'landing', c: st.c, i, t: st.t, s: ts, rw: this.runwayFor(prev.trk ?? trk) };
          this.landings.push([ts, item.rw, st.c]); this.emit(feed, item);
        }
      }
      st.pts.push(p); st.last = p;
      while (st.pts.length && st.pts[0].ts < ts - TRAIL_KEEP_S) st.pts.shift();
      this.detectHold(st, feed);
      this.detectGoAround(st, p, feed);
      this.detectSquawk(st, sq, ts, feed);
    }
    // holds that ended: no full turn for 5 minutes
    for (const st of this.ac.values()) {
      if (st.hold && !st.hold.closed && now - st.hold.end > HOLD_ACTIVE_S) {
        st.hold.closed = true;
        const h = st.hold;
        this.emit(feed, { kind: 'hold', c: st.c, i: st.i, t: st.t, s: h.start, e: h.end, min: Math.round((h.end - h.start) / 6) / 10,
          laps: Math.max(1, Math.round(h.turn / 360)), alt: h.alt, dist: h.dist, path: h.path });
      }
    }
    // forget aircraft not seen for 15 minutes
    for (const [i, st] of this.ac) if (now - st.last.ts > 900) this.ac.delete(i);
    this.landings = this.landings.filter(l => l[0] > now - 3600);
    this.takeoffs = this.takeoffs.filter(l => l[0] > now - 3600);
    this.seq += 1;
    return { tick: this.tick(now), feed };
  }

  detectHold(st, feed) {
    const pts = st.pts;
    const j = pts.length - 1;
    const pj = pts[j];
    if (pj.ground || pj.trk == null || pj.dist > 80 || (pj.alt != null && pj.alt < 1500)) return;
    // walk back over continuous airborne points inside the window, unwrapping the track
    let turn = 0, k = j, best = -1, minLat = pj.lat, maxLat = pj.lat, minLon = pj.lon, maxLon = pj.lon;
    while (k > 0) {
      const a = pts[k - 1], b = pts[k];
      if (a.ground || a.trk == null || b.ts - a.ts > MAX_GAP_S || pj.ts - a.ts > HOLD_WINDOW_S) break;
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
        dist: Math.round(pj.dist * 10) / 10, lat: pj.lat, lon: pj.lon, path: pts.slice(best).map(p => [p.lat, p.lon]), lastTs: pj.ts, closed: false };
      this.emit(feed, { kind: 'hold_start', c: st.c, i: st.i, t: st.t, s: start, alt: st.hold.alt, dist: st.hold.dist });
    } else {
      const h = st.hold;
      const prev = pts[j - 1];
      if (prev && pj.ts > h.lastTs) h.turn += Math.abs(((pj.trk - prev.trk + 540) % 360) - 180);
      h.end = pj.ts; h.lastTs = pj.ts; h.lat = pj.lat; h.lon = pj.lon; h.dist = Math.round(pj.dist * 10) / 10;
      h.path.push([pj.lat, pj.lon]);
      if (h.path.length > 600) h.path.shift();
    }
  }

  detectGoAround(st, p, feed) {
    if (p.ground) { st.app = null; return; }
    if (p.h == null) return;
    const recentlyDeparted = st.departedAt != null && p.ts - st.departedAt < 900;
    if (!recentlyDeparted && p.dist <= 6 && p.h < 1200 && (p.gs == null || p.gs < 200)) {
      if (!st.app) {
        // only a real approach: seen at least 800 ft higher within the last 5 minutes, closer now than then
        const earlier = st.pts.find(q => q.ts >= p.ts - 300 && q.h != null && q.h >= p.h + 800 && q.dist > p.dist);
        if (earlier) st.app = { minH: p.h, at: p.ts, lat: p.lat, lon: p.lon, trk: p.trk, done: false };
      } else if (!st.app.done && p.h < st.app.minH) Object.assign(st.app, { minH: p.h, at: p.ts, lat: p.lat, lon: p.lon, trk: p.trk });
    }
    if (st.app && !st.app.done && p.h > st.app.minH + 700 && (p.vr == null || p.vr > 300)) {
      st.app.done = true;
      this.emit(feed, { kind: 'go_around', c: st.c, i: st.i, t: st.t, s: st.app.at, rw: this.runwayFor(st.app.trk),
        lat: st.app.lat, lon: st.app.lon });
    }
    if (st.app && p.dist > 12) st.app = null;
  }

  detectSquawk(st, sq, ts, feed) {
    if (sq === '7500' || sq === '7600' || sq === '7700') {
      if (st.sqSince == null) st.sqSince = ts;
      if (!st.sqDone && ts - st.sqSince >= 30) { st.sqDone = true; this.emit(feed, { kind: 'emergency_squawk', c: st.c, i: st.i, t: st.t, s: st.sqSince, squawk: sq }); }
    } else st.sqSince = null;
  }

  phase(st, now) {
    const p = st.last;
    if (p.ground) return PH.GROUND;
    if (st.hold && !st.hold.closed && now - st.hold.end <= HOLD_ACTIVE_S) return PH.HOLD;
    if (st.departedAt != null && now - st.departedAt < 1800 && p.dist < 100) return PH.DEP;
    if (p.trk != null && p.dist < 100) {
      const off = angDiff(p.trk, bearing(p.lat, p.lon, this.apt.lat, this.apt.lon));
      const alt = p.alt ?? 0;
      if (off < 60 && (alt < 20000 || (alt < 32000 && (p.vr ?? 0) < -300))) return PH.ARR;
      if (off > 120 && (p.vr ?? 0) > 500 && alt < 20000 && p.dist < 60) return PH.DEP;
    }
    return PH.OTHER;
  }

  tick(now) {
    const rows = [], holds = [];
    let air100 = 0, air40 = 0, holding = 0;
    for (const st of this.ac.values()) {
      const p = st.last;
      if (now - p.ts > 90 || p.dist > 130) continue;
      const ph = this.phase(st, now);
      if (ph !== PH.GROUND) { if (p.dist <= 100) air100 += 1; if (p.dist <= 40) air40 += 1; }
      rows.push([st.i, st.c || null, st.t || null, p.lat, p.lon, p.alt == null ? null : Math.round(p.alt), p.trk,
        p.gs == null ? null : Math.round(p.gs), ph, p.vr == null ? null : Math.round(p.vr), Math.round((p.ts - now) * 10) / 10]);
      if (st.hold && !st.hold.closed) {
        const active = now - st.hold.end <= HOLD_ACTIVE_S;
        if (active) holding += 1;
        holds.push({ i: st.i, c: st.c, s: st.hold.start, e: st.hold.end, laps: Math.max(1, Math.round(st.hold.turn / 360)),
          alt: st.hold.alt, lat: st.hold.lat, lon: st.hold.lon, dist: st.hold.dist, active });
      }
    }
    const last = this.landings[this.landings.length - 1];
    return {
      now, seq: this.seq, epoch: 1, ac: rows, holds,
      state: { airborne_100nm: air100, airborne_40nm: air40, holding_now: holding,
        arrivals_60m: this.landings.length, departures_60m: this.takeoffs.length, arr_runway: last ? last[1] : null,
        recent_add_min: null, session_min: Math.round((now - this.started) / 60) },
    };
  }
}

export { distNm };
