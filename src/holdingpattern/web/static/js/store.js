// The static store: what the site shows for each Indian airport when nobody is connected live.
//
// It starts from the snapshot bundled with the build (data/india/snapshot.json, refreshed by
// scripts/update-static.mjs and the scheduled workflow) and is updated in the browser every time a live
// session receives newer data. Live updates are kept in localStorage, so the next visit opens with the
// most recent picture this browser has seen, even offline.
//
// Snapshot format (version 1):
//   { version, generated, source, airports: { ICAO: {
//       seen, air, arr, dep, holding, rw, types: {A20N: 4}, airlines: {IGO: 6},
//       inbound: [{c, t, alt, gs, dist, brg}], departing: [...],
//       holds: [{c, t, s, e, min, laps, alt, dist, lat, lon, path}], routes: [{c, t, ts, rw, sector, from_nm, pts}] } } }

const KEY = 'hp.snapshot.v1';
const HOLD_KEEP_S = 30 * 86400;
const MAX_HOLDS = 60;
const MAX_ROUTES = 24;

export function emptySnapshot() { return { version: 1, generated: 0, source: null, airports: {} }; }

function mergeAirport(old, neu) {
  if (!old) return structuredClone(neu);
  const newer = (neu.seen || 0) >= (old.seen || 0);
  const out = newer ? { ...old, ...neu } : { ...neu, ...old };
  // the traffic picture is the newest one; holds and routes accumulate
  const hk = h => `${h.c}|${Math.round(h.s / 60)}`;
  const holds = new Map();
  for (const h of [...(old.holds || []), ...(neu.holds || [])]) {
    const k = hk(h), prev = holds.get(k);
    if (!prev || (h.e || 0) >= (prev.e || 0)) holds.set(k, h);
  }
  const latest = Math.max(old.seen || 0, neu.seen || 0);
  out.holds = [...holds.values()].filter(h => (h.e || h.s) > latest - HOLD_KEEP_S).sort((a, b) => b.s - a.s).slice(0, MAX_HOLDS);
  const rk = r => `${r.c}|${Math.round(r.ts / 60)}`;
  const routes = new Map();
  for (const r of [...(old.routes || []), ...(neu.routes || [])]) routes.set(rk(r), r);
  out.routes = [...routes.values()].sort((a, b) => b.ts - a.ts).slice(0, MAX_ROUTES);
  return out;
}

/** Merge a newer snapshot into a base one. Pure: used by the browser and by scripts/update-static.mjs. */
export function mergeSnapshot(base, neu) {
  const out = { ...emptySnapshot(), ...(base || {}), airports: { ...(base?.airports || {}) } };
  if (!neu) return out;
  for (const [icao, a] of Object.entries(neu.airports || {})) out.airports[icao] = mergeAirport(out.airports[icao], a);
  out.generated = Math.max(out.generated || 0, neu.generated || 0);
  out.source = neu.source || out.source;
  return out;
}

export class SnapshotStore {
  constructor() {
    this.bundled = emptySnapshot();
    this.local = null;
    this.data = emptySnapshot();
    this.listeners = new Set();
  }

  /** Bundled snapshot from the build, then whatever this browser saved from earlier live sessions. */
  load(bundled) {
    this.bundled = bundled && bundled.airports ? bundled : emptySnapshot();
    try { const s = localStorage.getItem(KEY); this.local = s ? JSON.parse(s) : null; } catch (e) { this.local = null; }
    this.data = mergeSnapshot(this.bundled, this.local);
    this.changed();
  }

  /** Newer data from a live session: merge, persist, notify. */
  update(snap) {
    if (!snap || !snap.airports) return;
    this.local = mergeSnapshot(this.local, snap);
    this.data = mergeSnapshot(this.data, snap);
    try { localStorage.setItem(KEY, JSON.stringify(this.local)); } catch (e) {
      // storage full: keep only the traffic picture and the newest holds
      try {
        for (const a of Object.values(this.local.airports)) { a.routes = (a.routes || []).slice(0, 4); a.holds = (a.holds || []).slice(0, 20); }
        localStorage.setItem(KEY, JSON.stringify(this.local));
      } catch (e2) { /* private mode: in memory only */ }
    }
    this.changed();
  }

  clearLocal() { try { localStorage.removeItem(KEY); } catch (e) { /* ignore */ } this.local = null; this.data = mergeSnapshot(this.bundled, null); this.changed(); }

  on(fn) { this.listeners.add(fn); }
  changed() { for (const fn of this.listeners) fn(this); }

  airport(icao) { return this.data.airports[icao] || null; }
  get asOf() { return this.data.generated || 0; }
  get fromBrowser() { return !!this.local && (this.local.generated || 0) >= (this.bundled.generated || 0); }

  /** Every recorded hold, newest first, with its airport. */
  holds() {
    const out = [];
    for (const [icao, a] of Object.entries(this.data.airports)) for (const h of a.holds || []) out.push({ ...h, apt: icao });
    return out.sort((a, b) => b.s - a.s);
  }
}
