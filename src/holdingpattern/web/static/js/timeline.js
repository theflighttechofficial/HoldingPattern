// Two sources of "what is in the air at time T":
//  - Timeline: recorded replay documents (featured windows, whole days, simulated-live hours)
//  - LiveState: the server's live stream (SSE ticks), dead-reckoned between ticks
// Both answer the same questions, so the map and panels do not care which one is active.

export const PH = { OTHER: 0, ARR: 1, DEP: 2, HOLD: 3, GROUND: 4 };
const R_KM = 6371.0088;

export function distNm(lat1, lon1, lat2, lon2) {
  const r = Math.PI / 180;
  const a = Math.sin(((lat2 - lat1) * r) / 2) ** 2 + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin(((lon2 - lon1) * r) / 2) ** 2;
  return (2 * R_KM * Math.asin(Math.min(1, Math.sqrt(a)))) / 1.852;
}

export function bearing(lat1, lon1, lat2, lon2) {
  const r = Math.PI / 180;
  const y = Math.sin((lon2 - lon1) * r) * Math.cos(lat2 * r);
  const x = Math.cos(lat1 * r) * Math.sin(lat2 * r) - Math.sin(lat1 * r) * Math.cos(lat2 * r) * Math.cos((lon2 - lon1) * r);
  return ((Math.atan2(y, x) / r) + 360) % 360;
}

function median(xs) {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b), m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function lerpAngle(a, b, f) {
  const d = ((b - a + 540) % 360) - 180;
  return (a + d * f + 360) % 360;
}

function upper(arr, x, n) { // first index with arr[i] > x
  let lo = 0, hi = n;
  while (lo < hi) { const m = (lo + hi) >> 1; if (arr[m] <= x) lo = m + 1; else hi = m; }
  return lo;
}

function decode(tr, base) {
  const d = tr.d, n = d.length / 7;
  const o = { i: tr.i, c: tr.c, t: tr.t, a: tr.a, n, ts: new Float64Array(n), lat: new Float64Array(n), lon: new Float64Array(n),
    alt: new Int32Array(n), trk: new Int16Array(n), gs: new Int16Array(n), ph: new Int8Array(n) };
  let T = 0, LA = 0, LO = 0;
  for (let k = 0; k < n; k++) {
    const j = k * 7;
    T += d[j]; LA += d[j + 1]; LO += d[j + 2];
    o.ts[k] = base + T; o.lat[k] = LA / 1e4; o.lon[k] = LO / 1e4;
    o.alt[k] = d[j + 3]; o.trk[k] = d[j + 4]; o.gs[k] = d[j + 5]; o.ph[k] = d[j + 6];
  }
  return o;
}

function concatTracks(a, b) {
  const n = a.n + b.n;
  const out = { i: a.i, c: a.c || b.c, t: a.t || b.t, a: a.a || b.a, n };
  for (const k of ['ts', 'lat', 'lon', 'alt', 'trk', 'gs', 'ph']) {
    const arr = new a[k].constructor(n); arr.set(a[k], 0); arr.set(b[k], a.n); out[k] = arr;
  }
  // keep time order (chunks normally arrive in order; sort only if not)
  let sorted = true;
  for (let k = 1; k < n; k++) if (out.ts[k] < out.ts[k - 1]) { sorted = false; break; }
  if (!sorted) {
    const idx = [...out.ts.keys()].sort((p, q) => out.ts[p] - out.ts[q]);
    for (const k of ['ts', 'lat', 'lon', 'alt', 'trk', 'gs', 'ph']) { const src = out[k]; out[k] = new src.constructor(idx.map(j => src[j])); }
  }
  return out;
}

export class Timeline {
  constructor(apt) {
    this.apt = apt;
    this.tracks = new Map();
    this.events = []; this.evKeys = new Set();
    this.landings = []; this.takeoffs = []; this.lKeys = new Set();
    this.preds = []; this.pKeys = new Set();
    this.start = Infinity; this.end = -Infinity; this.step = 10;
    this.meta = {};
    this.byCallsign = new Map();
  }

  add(doc) {
    if (!doc || !doc.tracks) return;
    this.step = doc.step || this.step;
    this.start = Math.min(this.start, doc.start); this.end = Math.max(this.end, doc.end);
    this.meta = { ...this.meta, ...(doc.meta || {}) };
    for (const tr of doc.tracks) {
      const dec = decode(tr, doc.start);
      const ex = this.tracks.get(tr.i);
      this.tracks.set(tr.i, ex ? concatTracks(ex, dec) : dec);
      if (tr.c) this.byCallsign.set(tr.c, tr.i);
    }
    for (const e of doc.events || []) {
      const k = `${e.type}|${e.i}|${Math.round(e.s)}`;
      if (!this.evKeys.has(k)) { this.evKeys.add(k); this.events.push(e); }
    }
    for (const l of doc.landings || []) { const k = `L${l[2]}|${Math.round(l[0])}`; if (!this.lKeys.has(k)) { this.lKeys.add(k); this.landings.push(l); } }
    for (const l of doc.takeoffs || []) { const k = `T${l[2]}|${Math.round(l[0])}`; if (!this.lKeys.has(k)) { this.lKeys.add(k); this.takeoffs.push(l); } }
    for (const p of doc.predictions || []) { const k = `${p.c}|${Math.round(p.ts)}`; if (!this.pKeys.has(k)) { this.pKeys.add(k); this.preds.push(p); } }
    this.events.sort((a, b) => a.s - b.s);
    this.landings.sort((a, b) => a[0] - b[0]);
    this.takeoffs.sort((a, b) => a[0] - b[0]);
    this.preds.sort((a, b) => a.ts - b.ts);
    for (const tr of this.tracks.values()) { tr.t0 = tr.ts[0]; tr.t1 = tr.ts[tr.n - 1]; }
  }

  dropBefore(t) { // keep memory bounded for the endless simulated-live view
    for (const [icao, tr] of this.tracks) {
      if (tr.t1 < t) { this.tracks.delete(icao); continue; }
      const k = upper(tr.ts, t, tr.n);
      if (k > 0) {
        for (const f of ['ts', 'lat', 'lon', 'alt', 'trk', 'gs', 'ph']) tr[f] = tr[f].slice(k);
        tr.n -= k; tr.t0 = tr.ts[0];
      }
    }
    this.events = this.events.filter(e => (e.e ?? e.s) >= t);
    this.landings = this.landings.filter(l => l[0] >= t);
    this.takeoffs = this.takeoffs.filter(l => l[0] >= t);
    this.preds = this.preds.filter(p => (p.land ?? p.ts) >= t - 3600);
    this.start = Math.max(this.start, t);
  }

  get maxGap() { return Math.max(3 * this.step, 90); }
  get holdLast() { return Math.max(1.5 * this.step, 20); }

  sample(tr, T) {
    if (T < tr.t0 || T > tr.t1 + this.holdLast) return null;
    const k = upper(tr.ts, T, tr.n) - 1;
    if (k < 0) return null;
    const t = tr.ts;
    let lat, lon, alt, trk, gs, ph;
    const altAt = j => (tr.alt[j] <= 0 ? null : tr.alt[j] * 10);
    if (k < tr.n - 1 && t[k + 1] - t[k] <= this.maxGap) {
      const f = (T - t[k]) / (t[k + 1] - t[k]);
      lat = tr.lat[k] + (tr.lat[k + 1] - tr.lat[k]) * f;
      lon = tr.lon[k] + (tr.lon[k + 1] - tr.lon[k]) * f;
      const a0 = altAt(k), a1 = altAt(k + 1);
      alt = a0 == null ? a1 : a1 == null ? a0 : a0 + (a1 - a0) * f;
      const h0 = tr.trk[k], h1 = tr.trk[k + 1];
      trk = h0 < 0 ? (h1 < 0 ? bearing(tr.lat[k], tr.lon[k], tr.lat[k + 1], tr.lon[k + 1]) : h1) : h1 < 0 ? h0 : lerpAngle(h0, h1, f);
      gs = tr.gs[k] + (tr.gs[k + 1] - tr.gs[k]) * f;
      ph = f < 0.5 ? tr.ph[k] : tr.ph[k + 1];
    } else if (T - t[k] <= this.holdLast) {
      lat = tr.lat[k]; lon = tr.lon[k]; alt = altAt(k); trk = tr.trk[k] < 0 ? 0 : tr.trk[k]; gs = tr.gs[k]; ph = tr.ph[k];
    } else return null;
    return { i: tr.i, c: tr.c, t: tr.t, a: tr.a, lat, lon, alt, trk, gs, ph, k };
  }

  frame(T) {
    const out = [];
    for (const tr of this.tracks.values()) { const s = this.sample(tr, T); if (s) out.push(s); }
    return out;
  }

  trail(icao, T, secs) {
    const tr = this.tracks.get(icao);
    if (!tr) return [];
    let k = upper(tr.ts, T, tr.n) - 1;
    const out = [];
    const cur = this.sample(tr, T);
    if (cur) out.push([cur.lat, cur.lon, cur.ph]);
    while (k >= 0 && tr.ts[k] >= T - secs) {
      if (out.length > 1 && k < tr.n - 1 && tr.ts[k + 1] - tr.ts[k] > this.maxGap) break;
      out.push([tr.lat[k], tr.lon[k], tr.ph[k]]);
      k--;
    }
    return out.reverse();
  }

  trails(frame, T, secs) {
    const m = new Map();
    for (const a of frame) if (a.ph !== PH.GROUND) m.set(a.i, this.trail(a.i, T, secs));
    return m;
  }

  profile(icao, T) { // altitude profile of the current flight leg up to T
    const tr = this.tracks.get(icao);
    if (!tr) return [];
    let k = Math.min(upper(tr.ts, T, tr.n) - 1, tr.n - 1);
    const pts = [];
    while (k >= 0) {
      if (pts.length && tr.ts[k + 1] - tr.ts[k] > 900) break;
      if (tr.alt[k] >= 0) pts.push([tr.ts[k], tr.alt[k] * 10]);
      k--;
    }
    return pts.reverse();
  }

  holdsAt(T) {
    return this.events.filter(e => e.type === 'hold' && e.s <= T && T <= e.e)
      .map(e => ({ i: e.i, c: e.c, s: e.s, e: e.e, alt: e.alt, dist: e.dist, active: true, laps: e.laps, path: e.path }));
  }

  feedAt(T, n = 40) {
    const items = [];
    for (const e of this.events) {
      if (e.s > T) break;
      if (e.type === 'hold') {
        items.push({ kind: 'hold_start', s: e.s, c: e.c, i: e.i, alt: e.alt, dist: e.dist, ev: e });
        if (e.e <= T) items.push({ kind: 'hold', s: e.e, c: e.c, i: e.i, min: e.min, laps: e.laps, alt: e.alt, ev: e });
      } else items.push({ kind: e.type, s: e.e && e.type === 'suspected_diversion' ? e.s : e.s, c: e.c, i: e.i, rw: e.rw, to: e.to, squawk: e.squawk, ev: e });
    }
    for (const l of this.landings) { if (l[0] > T) break; items.push({ kind: 'landing', s: l[0], rw: l[1], c: l[2] }); }
    for (const l of this.takeoffs) { if (l[0] > T) break; items.push({ kind: 'takeoff', s: l[0], rw: l[1], c: l[2] }); }
    for (const p of this.preds) { if (p.ts > T) break; items.push({ kind: 'prediction', s: p.ts, c: p.c, pred: p.pred, prob: p.prob, lo: p.lo, hi: p.hi }); }
    items.sort((a, b) => b.s - a.s);
    return items.slice(0, n);
  }

  predsAt(T) {
    // what is known at T: the landing (and its actual extra time) once it happened, the next take-off once it happened
    return this.preds.filter(p => p.ts <= T).map(p => ({ ...p, actual: p.land != null && p.land <= T ? p.actual : null,
      land: p.land != null && p.land <= T ? p.land : null, dep_act: p.dep_act != null && p.dep_act <= T ? p.dep_act : null,
      div: p.div && this.events.some(e => e.type === 'suspected_diversion' && e.c === p.c && e.s <= T) ? p.div : null }))
      .sort((a, b) => b.ts - a.ts);
  }

  kpisAt(T, frame) {
    const apt = this.apt;
    let air100 = 0;
    for (const a of frame) if (a.ph !== PH.GROUND && distNm(a.lat, a.lon, apt.lat, apt.lon) <= 100) air100++;
    const arr = this.landings.filter(l => l[0] > T - 3600 && l[0] <= T);
    const dep = this.takeoffs.filter(l => l[0] > T - 3600 && l[0] <= T);
    const last = this.landings.filter(l => l[0] <= T).pop();
    const adds = this.landings.filter(l => l[0] > T - 2700 && l[0] <= T && l[3] != null).map(l => l[3]);
    return { airborne_100nm: air100, holding_now: this.holdsAt(T).length, arrivals_60m: arr.length, departures_60m: dep.length,
      arr_runway: last ? last[1] : null, recent_add_min: median(adds) };
  }

  eventMarks() { // for the replay timeline
    return this.events.filter(e => e.s >= this.start && e.s <= this.end && e.type !== 'emergency_squawk')
      .map(e => ({ t: e.s, kind: e.type === 'hold' ? 'hold' : e.type === 'suspected_diversion' ? 'dv' : 'ga', e }));
  }
}

export class LiveState {
  constructor(apt) {
    this.apt = apt;
    this.ac = new Map();       // icao -> {anchor, offset}
    this.trailsMap = new Map();
    this.feed = [];
    this.preds = new Map();
    this.holds = [];
    this.state = {};
    this.now = 0; this.recvAt = 0; this.seq = -1;
    this.trailS = 300;
  }

  nowT() { return this.now ? this.now + (performance.now() - this.recvAt) / 1000 : 0; }

  hello(msg) {
    this.trailS = msg.trail_s || 300;
    this.ac.clear(); this.trailsMap.clear(); this.feed = []; this.preds.clear();
    for (const [icao, pts] of Object.entries(msg.trails || {})) this.trailsMap.set(icao, pts.map(p => [p[1], p[2], null, p[0], p[3]]));
    this.tick(msg.tick, true);
    this.addFeed(msg.feed || []);
    for (const p of msg.predictions || []) this.preds.set(p.fid, p);
  }

  tick(msg, fresh) {
    if (!msg) return;
    const prevT = this.nowT();
    this.now = msg.now; this.recvAt = performance.now(); this.seq = msg.seq;
    const seen = new Set();
    for (const r of msg.ac) {
      const [i, c, t, lat, lon, alt, trk, gs, ph, vr, age, ap, d] = r;
      seen.add(i);
      const old = this.ac.get(i);
      const anchor = { i, c, t, lat, lon, alt, trk, gs, ph, vr, at: msg.now + (age || 0), ap: ap ?? null, d: d ?? null };
      let off = [0, 0];
      if (old && !fresh) { // blend from where the plane is drawn now to the new report
        const drawn = this.extrapolate(old, prevT);
        const target = this.extrapolate({ anchor, off: [0, 0] }, msg.now);
        off = [drawn.lat - target.lat, drawn.lon - target.lon];
        if (Math.abs(off[0]) > 0.05 || Math.abs(off[1]) > 0.05) off = [0, 0];
      }
      this.ac.set(i, { anchor, off, offAt: performance.now(), a: old?.a });
      const tr = this.trailsMap.get(i) || [];
      const lastPt = tr[tr.length - 1];
      if (!lastPt || anchor.at - (lastPt[3] ?? 0) >= 8) tr.push([lat, lon, ph, anchor.at, alt]);
      for (const p of tr) if (p[2] == null) p[2] = ph;
      while (tr.length && tr[0][3] < anchor.at - this.trailS) tr.shift();
      this.trailsMap.set(i, tr);
    }
    for (const i of [...this.ac.keys()]) if (!seen.has(i)) { this.ac.delete(i); this.trailsMap.delete(i); }
    this.holds = msg.holds || [];
    this.state = msg.state || {};
    this.airports = msg.airports || null;   // per-airport counts from the browser engine (India explorer)
  }

  addFeed(items) {
    for (const it of items) {
      if (it.kind === 'prediction' || it.kind === 'prediction_update') { this.preds.set(it.fid, it); if (it.kind === 'prediction_update') continue; }
      this.feed.push(it);
    }
    if (this.feed.length > 300) this.feed = this.feed.slice(-300);
  }

  extrapolate(st, T) {
    const a = st.anchor;
    let dt = Math.max(0, Math.min(20, T - a.at));
    if (a.ph === PH.GROUND || a.gs == null || a.trk == null) dt = 0;
    const dist = (a.gs || 0) * 1.852 * dt / 3600; // km
    const r = (a.trk || 0) * Math.PI / 180;
    let lat = a.lat + (dist * Math.cos(r)) / 110.57;
    let lon = a.lon + (dist * Math.sin(r)) / (111.32 * Math.cos(a.lat * Math.PI / 180));
    const fade = Math.max(0, 1 - (performance.now() - (st.offAt || 0)) / 1500);
    lat += (st.off?.[0] || 0) * fade; lon += (st.off?.[1] || 0) * fade;
    let alt = a.alt;
    if (alt != null && a.vr && a.ph !== PH.GROUND) alt = Math.max(0, alt + a.vr * dt / 60);
    return { ...a, lat, lon, alt };
  }

  frame(T) { return [...this.ac.values()].map(st => this.extrapolate(st, T)); }

  trails(frame) {
    const m = new Map();
    for (const a of frame) {
      if (a.ph === PH.GROUND) continue;
      const tr = (this.trailsMap.get(a.i) || []).map(p => [p[0], p[1], p[2]]);
      tr.push([a.lat, a.lon, a.ph]);
      m.set(a.i, tr);
    }
    return m;
  }

  profile(icao) { return (this.trailsMap.get(icao) || []).filter(p => p[3] != null && p[4] != null).map(p => [p[3], p[4]]); }

  holdsAt() { return this.holds.filter(h => h.active); }

  feedAt(T, n = 40) {
    const out = [];
    for (let k = this.feed.length - 1; k >= 0 && out.length < n; k--) {
      const it = this.feed[k];
      out.push(it.kind === 'hold' || it.kind === 'suspected_diversion' ? { ...it, ev: { ...it, type: it.kind } } : it);
    }
    return out;
  }

  predsAt() { return [...this.preds.values()].sort((a, b) => b.ts - a.ts); }

  kpisAt(T, frame) {
    let air100 = 0;
    const icao = this.apt.icao;
    for (const a of frame) {
      if (a.ph === PH.GROUND) continue;
      const attributed = a.ap != null && icao;
      if (attributed ? a.ap === icao : distNm(a.lat, a.lon, this.apt.lat, this.apt.lon) <= 100) air100++;
    }
    const holds = this.holdsAt().filter(h => !h.apt || !icao || h.apt === icao);
    return { ...this.state, airborne_100nm: air100, holding_now: holds.length };
  }
}
