// HoldingPattern website: live view (SSE or simulated), the India explorer, replays, insights, model and about.
import { MapView } from './map.js';
import { Timeline, LiveState, PH, distNm, bearing } from './timeline.js';
import { LiveEngine, runwayHeadings as headingsOf } from './engine.js';
import { Forecaster, decodeMetar } from './predict.js';
import { SnapshotStore } from './store.js';
import { createExplorer } from './explore.js';
import { airlineOf, flightNo, typeName, AIRLINES } from './ref.js';

const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const nf = (v, d = 0) => (v == null || Number.isNaN(v) ? '–' : Number(v).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d }));
const signed = (v, d = 1) => (v == null ? '–' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${nf(Math.abs(v), d)}`);
const PHASE = ['Other', 'Arriving', 'Departing', 'Holding', 'On ground'];
const PHASE_CLS = ['', 'arr', 'dep', 'hold', ''];
const COMPASS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
const ICON = {
  landing: '<path d="M3 17h18M5 13l14-3M15 6l4 4"/>',
  takeoff: '<path d="M3 19h18M5 15l13-7M14 5l5 2"/>',
  hold: '<rect x="3" y="8" width="18" height="8" rx="4"/>',
  hold_start: '<rect x="3" y="8" width="18" height="8" rx="4"/><path d="M17 12h.01"/>',
  go_around: '<path d="M4 18c4 0 6-3 8-8M12 10l-1 4M12 10l4 1"/><path d="M3 21h18"/>',
  touch_and_go: '<path d="M4 18c4 0 6-3 8-8M12 10l-1 4M12 10l4 1"/><path d="M3 21h18"/>',
  suspected_diversion: '<path d="M4 12h12M12 6l6 6-6 6"/><path d="M20 4v16"/>',
  emergency_squawk: '<path d="M12 3l9 16H3z"/><path d="M12 10v4M12 17v.5"/>',
  prediction: '<path d="M3 17l5-5 4 4 8-9"/>',
};

const App = {
  site: null, meta: null, api: false, view: 'live', map: null,
  liveKind: 'none', liveState: null, sim: null, liveOK: false,
  replay: null, selected: null, highlight: null, summary: null, model: null,
  // India explorer: reference data, the airport in focus, a flight filter and the static store
  airports: [], aptByIcao: new Map(), navaids: [], home: null, focus: null, filter: null,
  store: new SnapshotStore(), scope: 'india',
};
let X = null; // explorer (explore.js), created at boot

// ------------------------------------------------------------------ time in the airport's zone
let F = {};
function initFormats(tz) {
  const o = { timeZone: tz, hourCycle: 'h23' };
  F = {
    hm: new Intl.DateTimeFormat('en-GB', { ...o, hour: '2-digit', minute: '2-digit' }),
    hms: new Intl.DateTimeFormat('en-GB', { ...o, hour: '2-digit', minute: '2-digit', second: '2-digit' }),
    d: new Intl.DateTimeFormat('en-GB', { timeZone: tz, day: 'numeric', month: 'short' }),
    dw: new Intl.DateTimeFormat('en-GB', { timeZone: tz, weekday: 'short', day: 'numeric', month: 'short' }),
    iso: new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }),
    parts: new Intl.DateTimeFormat('en-US', { ...o, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }),
  };
  F.zone = tz === 'Asia/Kolkata' ? 'IST' : tz.split('/').pop().replace('_', ' ');
}
const hm = ts => F.hm.format(ts * 1000);
const hms = ts => F.hms.format(ts * 1000);
const dayLabel = ts => F.d.format(ts * 1000);
const localDate = ts => F.iso.format(ts * 1000);
function tzOffset(ts) {
  const p = Object.fromEntries(F.parts.formatToParts(ts * 1000).map(x => [x.type, x.value]));
  return Math.round(Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second) / 1000 - Math.floor(ts));
}
function localMidnight(date) {
  const [y, m, d] = date.split('-').map(Number);
  const g = Date.UTC(y, m - 1, d) / 1000;
  return g - tzOffset(g);
}
const secondsOfDay = ts => (((ts + tzOffset(ts)) % 86400) + 86400) % 86400;
const dateLabel = date => F.dw.format((localMidnight(date) + 43200) * 1000);
const isoTs = s => Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : `${s.slice(0, 23)}Z`) / 1000;
function rangeLabel(a, b, utc = false) { // "1–23 Nov" or "28 Nov – 3 Dec"; the archive's days are UTC days
  const da = new Date((a + (utc ? 0 : tzOffset(a))) * 1000), db = new Date((b + (utc ? 0 : tzOffset(b))) * 1000);
  const mon = d => d.toLocaleString('en-GB', { month: 'short', timeZone: 'UTC' });
  return mon(da) === mon(db) ? `${da.getUTCDate()}–${db.getUTCDate()} ${mon(db)}` : `${da.getUTCDate()} ${mon(da)} – ${db.getUTCDate()} ${mon(db)}`;
}
// train and test periods are arrival times, so they are labelled in local days (like the weekly results)
const trainLabel = () => { const tp = App.meta?.model?.train_period; return tp ? rangeLabel(isoTs(tp[0]), isoTs(tp[1])) : 'earlier weeks'; };
const periodLabel = () => { const sp = App.meta?.summary_period; return sp ? `${rangeLabel(localMidnight(sp[0]) + 3600, localMidnight(sp[1]) + 3600)} ${sp[1].slice(0, 4)}` : ''; };

// ------------------------------------------------------------------ data access
async function getJSON(path) {
  const r = await fetch(path, { cache: 'no-cache' });
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}
const paths = {
  meta: () => (App.api ? 'api/meta' : 'data/meta.json'),
  summary: () => (App.api ? 'api/summary' : 'data/summary.json'),
  model: () => (App.api ? 'api/model' : 'data/model.json'),
  replay: id => (App.api ? `api/replays/${encodeURIComponent(id)}` : `data/replays/${encodeURIComponent(id)}.json`),
  day: d => (App.api ? `api/days/${d}` : `data/days/${d}.json`),
  live: (d, h) => `data/live/${d}/${String(h).padStart(2, '0')}.json`,
};

let toastTimer;
function toast(msg, ms = 2600) {
  const el = $('#toast');
  el.textContent = msg; el.hidden = false;
  clearTimeout(toastTimer);
  if (ms) toastTimer = setTimeout(() => { el.hidden = true; }, ms);
}

// ------------------------------------------------------------------ simulated live (static site)
class SimLive {
  constructor(site) {
    this.day = site.demo_day; this.hours = new Set(site.live_hours || []);
    this.reset();
  }
  reset() { this.tl = new Timeline(App.meta.airport); this.loaded = new Set(); this.pending = new Set(); this.dayStart = localMidnight(this.day); this.lastH = null; }
  T() { return this.dayStart + secondsOfDay(Date.now() / 1000); }
  async load(h) {
    if (h < 0 || h > 23 || !this.hours.has(h) || this.loaded.has(h) || this.pending.has(h)) return;
    this.pending.add(h);
    try { this.tl.add(await getJSON(paths.live(this.day, h))); this.loaded.add(h); } catch (e) { console.warn(e); } finally { this.pending.delete(h); }
  }
  async ensure() {
    const T = this.T(), h = Math.floor((T - this.dayStart) / 3600);
    if (this.lastH != null && h < this.lastH) this.reset();
    this.lastH = h;
    await this.load(h - 1); await this.load(h);
    if (T - this.dayStart - h * 3600 > 2400) this.load(h + 1);
    if (this.loaded.size > 3) this.tl.dropBefore(T - 7200);
  }
}

// ------------------------------------------------------------------ live connection
// Order: Server-Sent Events, then polling (for networks that buffer event streams, such as Cloudflare
// quick tunnels), then the simulated day when this is a static build. A static build with a live_url
// keeps retrying the server every minute and switches to the real feed when it answers.
function liveBase() {
  if (App.api) return App.site.live ? '' : null;
  const u = App.site.live_url;
  return u ? u.replace(/\/*$/, '/') : null;
}

function connectSSE(base, timeoutMs) {
  return new Promise(resolve => {
    let done = false, es;
    try { es = new EventSource(`${base}api/live/stream`); } catch (e) { resolve(false); return; }
    const timer = setTimeout(() => { if (!done) { done = true; es.close(); resolve(false); } }, timeoutMs);
    es.addEventListener('hello', e => {
      const m = JSON.parse(e.data);
      App.liveSource = m.source; App.liveState.hello(m); App.liveOK = true; setPill();
      if (!done) {
        done = true; clearTimeout(timer); App.transport = 'sse'; resolve(true);
        // an open stream sends nothing inbound; hosts that sleep idle services (Render free) need a request now and then
        if (!App.beat) App.beat = setInterval(() => { if (!document.hidden) fetch(`${base}api/health`, { cache: 'no-store' }).catch(() => {}); }, 240000);
      }
    });
    es.addEventListener('tick', e => { App.liveState.tick(JSON.parse(e.data)); if (!App.liveOK) { App.liveOK = true; setPill(); } });
    es.addEventListener('feed', e => App.liveState.addFeed(JSON.parse(e.data)));
    es.onerror = () => { if (done && App.liveOK) { App.liveOK = false; setPill(); } };
  });
}

async function fetchTimeout(url, ms) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), ms);
  try {
    const r = await fetch(url, { signal: ctl.signal, cache: 'no-store' });
    if (!r.ok) throw new Error(`${r.status}`);
    return await r.json();
  } finally { clearTimeout(t); }
}

async function connectPoll(base) {
  let h;
  try { h = await fetchTimeout(`${base}api/live/snapshot`, 10000); } catch (e) { return false; }
  App.liveSource = h.source; App.liveState.hello(h); App.liveOK = true; App.transport = 'poll';
  let seq = h.tick?.seq ?? -1, feedN = h.feed_n || 0, epoch = h.tick?.epoch;
  const every = Math.max(1000, (h.snapshot_s || 2) * 1000);
  const step = async () => {
    try {
      const m = await fetchTimeout(`${base}api/live/poll?seq=${seq}&feed=${feedN}`, 8000);
      if (m.epoch !== epoch) {
        const n = await fetchTimeout(`${base}api/live/snapshot`, 10000);
        App.liveState.hello(n); seq = n.tick?.seq ?? -1; feedN = n.feed_n || 0; epoch = n.tick?.epoch;
      } else {
        if (m.tick) { App.liveState.tick(m.tick); seq = m.tick.seq; }
        if (m.feed?.length) App.liveState.addFeed(m.feed);
        feedN = m.feed_n;
      }
      if (!App.liveOK) { App.liveOK = true; setPill(); }
    } catch (e) { if (App.liveOK) { App.liveOK = false; setPill(); } }
    setTimeout(step, every);
  };
  setTimeout(step, every);
  return true;
}

async function connectLive(base) {
  App.liveState = new LiveState(App.meta.airport);
  const ok = (await connectSSE(base, App.api ? 12000 : 6000)) || (await connectPoll(base));
  if (ok) { App.liveKind = 'api'; stopSim(); setPill(); }
  return ok;
}

async function startSim(note) {
  if (App.api || App.sim || !App.site.live || !App.site.demo_day) return false;
  App.sim = new SimLive(App.site); App.liveKind = 'sim'; App.liveNote = note || '';
  await App.sim.ensure();
  App.simTimer = setInterval(() => App.sim && App.sim.ensure(), 5000);
  return true;
}

function stopSim() {
  if (App.simTimer) clearInterval(App.simTimer);
  App.simTimer = null; App.sim = null; App.liveNote = '';
}

async function startLive() {
  const base = liveBase();
  if (base === null) { if (!(await startSim())) App.liveKind = 'none'; return; }
  if (await connectLive(base)) return;
  if (App.api) { // same-origin server not answering yet (warming up): keep trying
    App.liveKind = 'api'; App.liveOK = false;
    const again = async () => { if (!(await connectLive(base))) setTimeout(again, 15000); };
    setTimeout(again, 15000);
    return;
  }
  await startSim('unreachable');
  const retry = async () => { if (App.liveKind === 'api') return; if (await connectLive(base)) toast('Connected to the live feed'); else setTimeout(retry, 60000); };
  setTimeout(retry, 60000);
}

// ------------------------------------------------------------------ "Connect live" on static hosting (Vercel)
// The site stays static until the visitor presses Connect. Then the page polls this site's /api/live function and
// runs the detectors in the browser (engine.js). Scope "india": every 2 s one request, alternating between the
// focused airport's area (every 6 s) and the next tile of the India sweep (each tile about every 45 s). Scope
// "airport": the focused airport's area only, every 5 s. Every 30 s what the session saw goes into the static store.
const canConnect = () => !App.api && !!App.site?.live_api;
const STEP_MS = 2000, AIRPORT_STEP_MS = 5000, STORE_EVERY_S = 30;

function liveUrl(q) { const b = App.site.live_api; return q ? `${b}${b.includes('?') ? '&' : '?'}${q}` : b; }
function focusQuery() { const f = App.focus || App.home; return `lat=${f.lat.toFixed(2)}&lon=${f.lon.toFixed(2)}&r=130`; }

function setConnectBtn(state) {
  const b = $('#connect');
  b.hidden = !canConnect();
  b.disabled = state === 'connecting';
  b.classList.toggle('on', state === 'connected');
  b.textContent = state === 'connecting' ? 'Connecting…' : state === 'connected' ? 'Disconnect' : 'Connect live';
  b.setAttribute('aria-pressed', String(state === 'connected'));
}

function newEngine() {
  const opts = App.airports.length ? { airports: App.airports, maxGap: App.scope === 'india' ? 60 : 30 } : {};
  const e = new LiveEngine({ ...App.meta.airport }, headingsOf(App.meta.runways), opts);
  e.setFocus(App.focus.icao);
  return e;
}

// ------------------------------------------------------------------ forecasts in the browser (predict.js)
// On Connect, the page loads the exported model (data/model-trees.json, about 1.5 MB, ~300 KB compressed) and the
// latest Chennai METARs from this site's /api/metar function (refreshed every 10 minutes), and the live engine
// forecasts every arrival that crosses 100 NM. Without them the live map works as before, just without forecasts.
const METAR_EVERY_MS = 600000;

async function loadForecaster() {
  if (App.forecaster !== undefined) return App.forecaster;
  try {
    const model = await getJSON('data/model-trees.json');
    App.forecaster = new Forecaster(model);
  } catch (e) {
    App.forecaster = null;   // no model in this build: live view without forecasts
  }
  return App.forecaster;
}

async function refreshMetar() {
  const url = App.site?.metar_api;
  if (!url) return;
  try {
    const d = await fetchTimeout(url, 10000);
    const obs = (d.obs || []).filter(o => o.raw && o.ts).map(o => ({ ...decodeMetar(o.raw), ts: o.ts })).sort((x, y) => x.ts - y.ts);
    if (obs.length) App.metar = obs;
  } catch (e) { /* weather is optional: forecasts go on without it */ }
}

/** The METAR in force at ts: the latest report at or before it, no older than the model's limit (3 hours). */
function metarAt(ts) {
  const obs = App.metar || [], maxAge = App.forecaster?.m.metar_max_age_s || 10800;
  for (let k = obs.length - 1; k >= 0; k--) if (obs[k].ts <= ts) return ts - obs[k].ts <= maxAge ? obs[k] : null;
  return null;
}

async function connectDirect() {
  if (App.direct || !canConnect()) return;
  setConnectBtn('connecting');
  const engine = newEngine();
  const fc = await loadForecaster();
  if (fc) {
    await refreshMetar();
    engine.setForecaster(fc, metarAt);
  }
  let snap;
  try {
    snap = await fetchTimeout(liveUrl(focusQuery()), 12000);
    if (!snap || !Array.isArray(snap.ac)) throw new Error(snap?.error || 'unexpected answer');
  } catch (e) {
    setConnectBtn('idle');
    toast(`Live feed unavailable right now (${e.message}). Still showing static data.`, 6000);
    return;
  }
  const first = engine.ingest(snap);
  App.liveState = new LiveState(App.focus);
  App.liveState.hello({ tick: first.tick, trails: {}, feed: first.feed, predictions: [], trail_s: 300, snapshot_s: STEP_MS / 1000 });
  App.liveSource = { kind: 'live', direct: true, name: snap.source };
  const multi = App.scope === 'india' && App.airports.length > 0;
  App.direct = { engine, multi, fails: 0, timer: null, hideTimer: null, k: 1, tile: 0, tiles: 15, tilesOk: new Set(),
    base: multi ? STEP_MS : AIRPORT_STEP_MS, interval: multi ? STEP_MS : AIRPORT_STEP_MS, storedAt: snap.now };
  stopSim();
  App.liveKind = 'api'; App.liveOK = true; App.selected = null; App.highlight = null;
  if (App.replay) closeReplay(false);
  const step = async () => {
    const d = App.direct;
    if (!d) return;
    const useTile = d.multi && d.k % 3 !== 0;
    const q = useTile ? `tile=${d.tile}` : focusQuery();
    d.k += 1;
    try {
      const s = await fetchTimeout(liveUrl(q), 12000);
      if (!Array.isArray(s.ac)) throw new Error(s.error || 'unexpected answer');
      if (App.direct !== d) return;
      if (useTile) { d.tiles = s.tiles || d.tiles; d.tilesOk.add(d.tile); d.tile = (d.tile + 1) % d.tiles; }
      const out = d.engine.ingest(s);
      App.liveState.tick(out.tick);
      if (out.feed.length) App.liveState.addFeed(out.feed);
      d.fails = 0; d.interval = Math.max(d.base, d.interval * 0.8); App.liveSource.name = s.source;
      if (!App.liveOK) { App.liveOK = true; setPill(); }
      if (s.now - d.storedAt >= STORE_EVERY_S) { d.storedAt = s.now; App.store.update(d.engine.snapshot(s.now)); }
    } catch (e) {
      if (App.direct !== d) return;
      if (useTile) d.tile = (d.tile + 1) % d.tiles;   // a refused tile is skipped, not retried at once
      d.fails += 1; d.interval = Math.min(10000, d.interval * 1.6);
      if (d.fails >= 5 && App.liveOK) { App.liveOK = false; setPill(); }   // single refusals are normal in the sweep
      if (d.fails >= 10) { disconnectDirect(); toast('Lost the live feed, so this is static data again.', 6000); return; }
    }
    d.timer = setTimeout(step, d.interval);
  };
  App.direct.timer = setTimeout(step, App.direct.interval);
  if (fc) App.direct.metarTimer = setInterval(refreshMetar, METAR_EVERY_MS);
  setConnectBtn('connected'); setPill();
  if (App.view !== 'live') setView('live');
  toast(multi ? `Live: ${snap.ac.length} aircraft around ${App.focus.iata || App.focus.icao} now; sweeping the rest of India` : `Live: ${snap.ac.length} aircraft around ${App.focus.iata || App.focus.icao} right now`);
}

function disconnectDirect() {
  const d = App.direct;
  if (!d) return;
  clearTimeout(d.timer); clearTimeout(d.hideTimer); clearInterval(d.metarTimer);
  if (App.liveState?.now) App.store.update(d.engine.snapshot(App.liveState.now));   // keep what this session saw
  App.direct = null; App.liveState = null; App.liveSource = null; App.liveOK = false; App.liveKind = 'none';
  App.selected = null; App.highlight = null;
  setConnectBtn('idle');
  startSim().then(() => setPill());
}

function setScope(scope) {
  if (App.scope === scope) return;
  App.scope = scope;
  try { localStorage.setItem('hp.scope', scope); } catch (e) { /* ignore */ }
  if (App.direct) { disconnectDirect(); connectDirect(); }
}

// ------------------------------------------------------------------ airport focus, filter, map overlays
function focusAirport(apt, { fly = true, nm } = {}) {
  if (!apt) return;
  if (apt !== App.focus && $('#chart').open) closeChart();   // the dialog belongs to the previous airport
  App.focus = apt;
  App.map.setFocus(apt);
  if (fly) App.map.flyTo(apt.lat, apt.lon, nm || (App.map.w < 600 ? 45 : 75));
  if (App.direct) {
    App.direct.engine.setFocus(apt.icao);
    if (App.liveState) App.liveState.apt = apt;
  }
  lastOverlayAt = 0;
  if (App.view === 'live') history.replaceState(null, '', `#apt-${apt.icao}`);
}

function aptFrom(code) {
  if (!code) return null;
  const c = String(code).toUpperCase();
  return App.aptByIcao.get(c) || App.airports.find(a => a.iata === c) || null;
}

const matchFilter = a => {
  const f = App.filter;
  if (!f) return true;
  return f.kind === 'airline' ? !!a.c && a.c.startsWith(f.code) : f.kind === 'type' ? a.t === f.code : true;
};
function setFilter(f) {
  App.filter = f;
  App.map.filter = f ? matchFilter : null;
  App.map.dirty = true;
}

function filterSection(frame) {
  const f = App.filter;
  if (!f) return '';
  const label = f.kind === 'airline' ? (AIRLINES[f.code]?.[0] || f.code) : (typeName(f.code) || f.code);
  const list = frame.filter(a => a.ph !== PH.GROUND && matchFilter(a));
  return `<section class="card filter-card"><div class="ph"><h2>${esc(label)}</h2><small>${list.length} in the air on this map</small>
    <button class="x" data-act="clear-filter" aria-label="Clear the filter">&times;</button></div>
    ${list.length ? `<ul class="list">${list.slice(0, 12).map(a => `<li><button class="row" data-act="sel" data-i="${esc(a.i)}" data-c="${esc(a.c || '')}">
      <span class="ic ${PHASE_CLS[a.ph]}"><svg viewBox="0 0 24 24">${ICON.prediction}</svg></span>
      <span class="main"><div class="t1">${esc(a.c || a.i)} ${flightNo(a.c) ? `<span class="note">${esc(flightNo(a.c))}</span>` : ''}</div><div class="t2">${[airlineOf(a.c), typeName(a.t), PHASE[a.ph], a.ap ? `near ${X.aptLabel(a.ap)}` : null].filter(Boolean).map(esc).join(' · ')}</div></span>
      <span class="side">${a.alt == null ? '–' : `${nf(Math.round(a.alt / 100) * 100)} ft`}</span></button></li>`).join('')}</ul>` : '<p class="empty">None in the air on this map right now.</p>'}</section>`;
}

let lastOverlayAt = 0;
function updateOverlays(s, T, frame) {
  if (!X) return;
  App.map.setOverlays(X.overlays(s, T));
  const act = new Set();
  if (s?.airports) for (const [icao, st] of Object.entries(s.airports)) if (st.rw) act.add(`${icao}|${st.rw}`);
  if (s && !App.liveSource?.direct) { const k = s.kpisAt(T, frame); if (k.arr_runway) act.add(`${App.home.icao}|${k.arr_runway}`); }
  // airports the live source does not cover: the runway in use when last recorded
  if (!App.direct?.multi) {
    for (const [icao, a] of Object.entries(App.store.data.airports)) {
      const coveredHome = icao === App.home.icao && s && !App.replay;
      if (a.rw && !coveredHome && !(App.direct && X.liveCovers(App.aptByIcao.get(icao)))) act.add(`${icao}|${a.rw}`);
    }
  }
  App.map.activeRunways = act;
}

document.addEventListener('visibilitychange', () => { // don't keep polling for a tab nobody is looking at
  const d = App.direct;
  if (!d) { if (!document.hidden && App.pausedHidden) { App.pausedHidden = false; toast('Live feed paused while the tab was hidden. Press Connect live to resume.', 6000); } return; }
  if (document.hidden) d.hideTimer = setTimeout(() => { disconnectDirect(); App.pausedHidden = true; }, 300000);
  else clearTimeout(d.hideTimer);
});

// ------------------------------------------------------------------ sources
const source = () => (App.replay ? App.replay.tl : App.liveKind === 'api' ? App.liveState : App.liveKind === 'sim' ? App.sim.tl : null);
function nowT() {
  if (App.replay) return App.replay.T;
  if (App.liveKind === 'api') return App.liveState.nowT() || Date.now() / 1000;
  if (App.liveKind === 'sim') return App.sim.T();
  return Date.now() / 1000;
}

function setPill() {
  const pill = $('#pill'), txt = $('#pill-text');
  pill.className = 'pill';
  let label, title = '';
  if (App.replay) { pill.classList.add('replay'); label = `Replay · ${dayLabel(App.replay.T)}`; title = App.replay.title || ''; }
  else if (App.liveKind === 'api') {
    const s = App.liveSource || {};
    if (!App.liveOK) { pill.classList.add('off'); label = 'Reconnecting'; }
    else if (s.kind === 'live') { pill.classList.add('live'); label = 'Live'; title = 'Real-time ADS-B feed'; }
    else { pill.classList.add('sim'); label = `Simulated live · ${s.day ? dayLabel(localMidnight(s.day) + 43200) : ''}`; title = 'A recorded day replayed in step with the clock'; }
  } else if (App.liveKind === 'sim') { pill.classList.add('sim'); label = `Simulated live · ${dayLabel(App.sim.dayStart + 43200)}`; title = 'A recorded day replayed in step with the clock'; }
  else { pill.classList.add('off'); label = 'No live feed'; }
  txt.textContent = label; pill.title = title;
}

// ------------------------------------------------------------------ views and routing
function setView(view, push = true) {
  App.view = view;
  const main = $('#main');
  main.dataset.view = view;
  const isPage = ['insights', 'model', 'about', 'arrivals'].includes(view);
  main.classList.toggle('pageview', isPage);
  for (const b of document.querySelectorAll('[data-view]')) {
    if (b.closest('.tabs')) b.setAttribute('aria-selected', String(b.dataset.view === view));
    if (b.closest('.tabbar')) { if (b.dataset.view === view) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); }
  }
  $('#page-insights').hidden = view !== 'insights';
  $('#page-model').hidden = view !== 'model';
  $('#page-about').hidden = view !== 'about';
  $('#page-arrivals').hidden = view !== 'arrivals';
  $('#panel-live').hidden = view !== 'live';
  $('#panel-replays').hidden = view !== 'replays';
  if (view === 'live' && App.replay) closeReplay(false);
  if (['insights', 'model', 'about'].includes(view)) endJudge();
  if (view === 'insights') renderInsights();
  if (view === 'model') renderModel();
  if (view === 'about') renderAbout();
  if (view === 'arrivals') renderArrivals();
  if (view === 'replays') renderReplaysList(true);
  if (!isPage) { App.map.resize(); App.map.dirty = true; }
  lastPanelKey = '';
  if (push) history.replaceState(null, '', `#${view}`);
}

// Hash routes are plain names (letters, digits, hyphens) so they survive hosts that only pass #name:
// #live #replays #insights #model #about #replay-<id> #day-YYYY-MM-DD #apt-<ICAO or IATA>
function route() {
  const h = decodeURIComponent(location.hash.slice(1));
  let m;
  if (h === 'judge') { if (!App.judge) startJudge(); return; }
  if ((m = h.match(/^replay-([a-z0-9-]+)$/))) { setView('replays', false); openReplay({ kind: 'featured', id: m[1] }); return; }
  if ((m = h.match(/^day-(\d{4}-\d{2}-\d{2})$/))) { setView('replays', false); openReplay({ kind: 'day', date: m[1] }); return; }
  if ((m = h.match(/^apt-([A-Za-z0-9]{3,4})$/))) { setView('live', false); const a = aptFrom(m[1]); if (a) focusAirport(a, { fly: true }); return; }
  setView(['live', 'arrivals', 'replays', 'insights', 'model', 'about'].includes(h) ? h : 'live', false);
}

// ------------------------------------------------------------------ replays
async function openReplay({ kind, id, date, t, focus }) {
  let doc, title, blurb, spec;
  try {
    toast('Loading replay…', 0);
    if (kind === 'featured') {
      spec = App.meta.featured.find(f => f.id === id);
      if (!spec) throw new Error('unknown replay');
      doc = await getJSON(paths.replay(id));
      title = spec.title; blurb = spec.blurb; focus = focus || spec.focus;
    } else {
      doc = await getJSON(paths.day(date));
      title = `${dateLabel(date)} · whole day`; blurb = '';
    }
    $('#toast').hidden = true;
  } catch (e) {
    toast(App.api ? 'That replay is not available on this server.' : 'That replay is not part of this static build.');
    return;
  }
  const tl = new Timeline(App.meta.airport);
  tl.add(doc);
  if (App.focus && App.focus.icao !== App.home.icao) focusAirport(App.home, { fly: true });
  App.replay = { tl, kind, id, date: date || spec?.date, T: Math.max(tl.start, Math.min(tl.end, t ?? tl.start)), playing: true,
    speed: kind === 'featured' ? 30 : 60, title, blurb, focus, focusIcao: focus ? tl.byCallsign.get(focus) : null };
  App.selected = null;
  App.map.focusLabels = new Set(focus ? [focus] : []);
  $('#speed').value = String(App.replay.speed);
  $('#player').hidden = false;
  $('#pp').classList.remove('paused'); $('#pp').setAttribute('aria-label', 'Pause');
  renderTicks();
  if (App.view !== 'replays') setView('replays', false);
  renderReplaysList(true);
  setPill();
  const hash = kind === 'featured' ? `#replay-${id}` : `#day-${date}`;
  history.replaceState(null, '', hash);
  const ft = App.replay.focusIcao && tl.tracks.get(App.replay.focusIcao);
  if (kind === 'day' && t && ft) {
    const s = tl.sample(ft, App.replay.T) || tl.sample(ft, Math.max(ft.t0, Math.min(ft.t1, App.replay.T + 300)));
    if (s) App.map.centerOn(s.lat, s.lon, 1.2);
  }
}

function closeReplay(goLive = true) {
  endJudge();
  App.replay = null; App.highlight = null; App.selected = null;
  App.map.focusLabels = new Set();
  $('#player').hidden = true;
  setPill(); renderReplaysList(true);
  if (goLive) setView('live');
}

function renderTicks() {
  const r = App.replay, el = $('#ticks');
  if (!r) { el.innerHTML = ''; return; }
  const span = r.tl.end - r.tl.start;
  el.innerHTML = r.tl.eventMarks().map(m => `<span class="${m.kind === 'hold' ? '' : m.kind}" style="left:${((m.t - r.tl.start) / span) * 100}%"></span>`).join('');
}

function syncPlayer() {
  const r = App.replay;
  if (!r) return;
  const span = r.tl.end - r.tl.start;
  if (!seeking) $('#seek').value = String(Math.round(((r.T - r.tl.start) / span) * 1000));
  $('#ptime').textContent = `${dayLabel(r.T)} ${hm(r.T)}`;
}
let seeking = false;

// ------------------------------------------------------------------ judge mode
// A guided replay for judges and first-time visitors (the Judge mode button, or #judge): a featured night from a set
// time at 30x with the forecasts on screen, then a jump to one flight's hold, followed to its end. The captions are
// written from the replay's own data and follow replay time, so pausing or seeking keeps them in step.
async function startJudge() {
  const J = App.meta?.judge;
  if (!J) return;
  endJudge();
  if (App.direct) disconnectDirect();
  await openReplay({ kind: 'featured', id: J.replay, t: J.start });
  const r = App.replay;
  if (!r || r.id !== J.replay) return;
  r.speed = J.speed; $('#speed').value = String(J.speed);
  r.focusCleared = true;                       // select the flight at the jump, not before
  const ev = r.tl.events;
  const hold = ev.find(e => e.type === 'hold' && e.c === J.focus);
  const div = ev.find(e => e.type === 'suspected_diversion' && e.c === J.focus && (!hold || e.s >= hold.s));
  App.judge = { J, icao: r.tl.byCallsign.get(J.focus), hold, div, stage: -1, jumped: false, drawnAt: 0 };
  const home = App.home || App.meta.airport;
  App.map.flyTo(home.lat, home.lon, 110);
  $('#judge-card').hidden = false;
  history.replaceState(null, '', '#judge');
}

function endJudge() {
  if (!App.judge) return;
  App.judge = null;
  const card = $('#judge-card');
  card.hidden = true; card.innerHTML = '';
}

function judgeStage(T) {
  const j = App.judge, h = j.hold;
  if (!j.jumped) return 0;
  if (!h || T < h.e) return 1;
  if (T < h.e + 600) return 2;
  return 3;
}

function judgeTick(T) {
  const j = App.judge, r = App.replay;
  if (!r) { endJudge(); return; }
  if (!j.jumped && T >= j.J.jump_at && j.hold) {
    // the jump: a minute before the hold starts, with the flight selected and the hold in view
    j.jumped = true;
    r.T = Math.max(r.tl.start, j.hold.s - 60);
    App.selected = j.icao; App.highlight = null;
    const mid = j.hold.path?.[Math.floor((j.hold.path.length || 1) / 2)];
    const home = App.home || App.meta.airport;
    if (mid) App.map.flyTo((mid[0] + home.lat) / 2, (mid[1] + home.lon) / 2, 45);
  }
  const stage = judgeStage(r.T);
  const now = performance.now();
  if (stage === j.stage && now - j.drawnAt < 1000) return;
  j.stage = stage; j.drawnAt = now;
  renderJudge(r.T);
}

function renderJudge(T) {
  const j = App.judge, r = App.replay;
  if (!j || !r) return;
  const { J, hold: h, div } = j;
  const preds = r.tl.predsAt(T);
  const fc = r.tl.preds.find(p => p.c === J.focus && (!h || p.ts <= h.s));
  const tn = typeName(r.tl.tracks.get(j.icao)?.t || fc?.t) || 'aircraft';
  const an = /^[AEIOU]/.test(tn) ? 'an' : 'a';
  let text;
  if (j.stage === 0) {
    text = `Diwali night at ${esc(App.meta.airport.iata)}, ${dateLabel(F.iso.format(T * 1000))}, replayed at ${nf(r.speed)}×. Every arrival gets a forecast the moment it crosses 100 NM: the extra minutes it will need to reach the runway, a likely range, the chance it holds and the inputs that moved the forecast. They appear in the list as each aircraft crosses the ring.`;
  } else if (j.stage === 1 && h) {
    let call = '';
    if (fc) {
      const said = `at 100 NM (${hm(fc.ts)}) it gave ${signed(fc.pred)} min and ${holdChance(fc.prob)} chance of holding`;
      call = fc.prob < 0.2 ? ` The forecast missed this one: ${said}.` : fc.prob >= 0.5 ? ` The forecast saw it coming: ${said}.` : ` ${said[0].toUpperCase()}${said.slice(1)}.`;
    }
    const at = h.path?.length ? h.path[Math.floor(h.path.length / 2)] : null;
    // distance as the detector reports it (as in the replay's blurb), direction from the middle of the pattern
    const apt = App.meta.airport;
    const where = h.dist != null ? `${nf(h.dist)} NM${at ? ` ${COMPASS[Math.round(bearing(apt.lat, apt.lon, at[0], at[1]) / 45) % 8]} of ${apt.iata}` : ' out'}` : at ? dirWord(at[0], at[1]) : '';
    text = `<b>${esc(J.focus)}</b>, ${an} ${esc(tn)}, starts holding ${esc(where)}${h.alt ? ` at ${nf(Math.round(h.alt / 100) * 100)} ft` : ''} at ${hm(h.s)}.${call} ${esc(J.weather || '')}`;
  } else if (j.stage === 2 && h) {
    const fuel = h.fuel ? ` Holding burned about ${nf(Math.round(h.fuel / 10) * 10)} kg of fuel (${nf(h.fuel * 3.16 / 1000, 1)} t of CO₂).` : '';
    text = `After ${nf(h.min, 0)} minutes and ${nf(h.laps)} laps, <b>${esc(J.focus)}</b> gives up at ${hm(h.e)}${div?.to ? ` and turns for ${esc(div.to === 'BLR' ? 'Bengaluru (BLR)' : div.to)}` : ''}.${fuel}`;
  } else {
    text = `Every hold, go-around and diversion here was found in open ADS-B data, and every arrival was forecast at 100 NM and scored when it landed. The Arrivals board does the same for the flights in the air right now.`;
  }
  const rows = preds.slice(0, 3).map(p => `<li${p.c === J.focus ? ' class="me"' : ''}><b>${esc(p.c)}</b><span>${signed(p.pred)} min${p.lo != null && p.hi != null ? ` <small>(${signed(p.lo)} to ${signed(p.hi)})</small>` : ''}</span><span>${p.prob != null ? `${holdChance(p.prob)} hold` : ''}</span><span>${p.div ? `diverted to ${esc(p.div)}` : p.actual != null ? `actual ${signed(p.actual)}` : '<small>in the air</small>'}</span></li>`).join('');
  const dots = [0, 1, 2, 3].map(k => `<i class="${k <= j.stage ? 'on' : ''}"></i>`).join('');
  const end = j.stage === 3 ? `<div class="jbtns"><button class="btn" data-act="judge-view" data-v="arrivals">Arrivals board</button><button class="btn" data-act="judge-view" data-v="model">How accurate is it?</button><button class="btn" data-act="judge-again">Watch again</button></div>` : '';
  put($('#judge-card'), `<div class="jhead"><b>Judge mode</b><span class="jdots" aria-hidden="true">${dots}</span><button class="jx" data-act="judge-exit" aria-label="Leave judge mode">&times;</button></div>
    <p>${text}</p>
    ${rows ? `<p class="jsub">Latest forecasts at 100 NM</p><ul class="jlist">${rows}</ul>` : ''}${end}`);
}

function onJudgeClick(e) {
  const b = e.target.closest('[data-act]');
  if (!b) return;
  if (b.dataset.act === 'judge-exit') { endJudge(); return; }
  if (b.dataset.act === 'judge-again') { startJudge(); return; }
  if (b.dataset.act === 'judge-view') { const v = b.dataset.v; endJudge(); setView(v); }
}

// ------------------------------------------------------------------ panels
let lastPanelKey = '';
const panelCache = new Map();
function put(el, html) { if (panelCache.get(el) !== html) { el.innerHTML = html; panelCache.set(el, html); } }

function kpiTiles(k) {
  const add = k.recent_add_min;
  return `<div class="kpis">
    <div class="kpi"><div class="v">${nf(k.airborne_100nm)}</div><div class="l">Airborne within 100 NM</div></div>
    <div class="kpi hold"><div class="v">${nf(k.holding_now)}</div><div class="l">Holding now</div></div>
    <div class="kpi"><div class="v">${k.arr_runway ? esc(k.arr_runway) : '–'}</div><div class="l">Arrival runway</div></div>
    <div class="kpi"><div class="v">${nf(k.arrivals_60m)}</div><div class="l">${k.session_min != null && k.session_min < 60 ? 'Arrivals since you connected' : 'Arrivals, last hour'}</div></div>
    <div class="kpi"><div class="v">${nf(k.departures_60m)}</div><div class="l">${k.session_min != null && k.session_min < 60 ? 'Departures since you connected' : 'Departures, last hour'}</div></div>
    ${k.session_min != null
      ? `<div class="kpi"><div class="v">${nf(k.session_min)}<small>min</small></div><div class="l">Connected</div></div>`
      : `<div class="kpi"><div class="v">${add == null ? '–' : signed(add)}<small>${add == null ? '' : 'min'}</small></div><div class="l">Extra arrival time, median 45 min</div></div>`}
  </div>`;
}

function dirWord(lat, lon) {
  const apt = App.focus || App.meta.airport;
  const d = distNm(apt.lat, apt.lon, lat, lon);
  if (d < 2) return `at ${apt.iata}`;
  return `${nf(d)} NM ${COMPASS[Math.round(bearing(apt.lat, apt.lon, lat, lon) / 45) % 8]} of ${apt.iata || apt.icao}`;
}

function holdRows(holds, T) {
  if (!holds.length) return '<p class="empty">No aircraft holding.</p>';
  return `<ul class="list">${holds.map(h => `<li><button class="row" data-act="sel" data-i="${esc(h.i)}" data-c="${esc(h.c)}">
    <span class="ic hold"><svg viewBox="0 0 24 24">${ICON.hold}</svg></span>
    <span class="main"><div class="t1">${esc(h.c || h.i)}</div><div class="t2">since ${hm(h.s)} · ${h.alt ? `${nf(Math.round(h.alt / 100) * 100)} ft` : ''}${h.lat != null ? ` · ${dirWord(h.lat, h.lon)}` : h.dist != null ? ` · ${nf(h.dist)} NM out` : ''}</div></span>
    <span class="side"><b>${nf(Math.max(0, (T - h.s) / 60))}</b> min</span></button></li>`).join('')}</ul>`;
}

function predRows(preds) {
  if (!preds.length) return '<p class="empty">No arrival has crossed 100 NM yet.</p>';
  const max = Math.max(5, ...preds.map(p => Math.abs(p.pred || 0)), ...preds.map(p => Math.abs(p.actual || 0)));
  return `<ul class="list">${preds.slice(0, 10).map(p => `<li><button class="row" data-act="sel" data-c="${esc(p.c)}" data-i="${esc(p.i || '')}">
    <span class="ic"><svg viewBox="0 0 24 24">${ICON.prediction}</svg></span>
    <span class="main"><div class="t1">${esc(p.c)} <span class="chip">${esc(p.a || p.t || '')}</span></div>
      <div class="t2">at 100 NM ${hm(p.ts)}${p.prob != null ? ` · ${holdChance(p.prob)} chance of holding` : ''}${p.fuel != null && p.fuel >= 10 ? ` · ~${nf(p.fuel)} kg holding fuel expected` : ''}</div>
      <div class="bar"><i style="width:${Math.max(2, (Math.max(0, p.pred || 0) / max) * 100)}%"></i></div>
      ${p.why && p.why.length ? `<div class="why">${p.why.map(esc).join(' · ')}</div>` : ''}</span>
    <span class="side">predicted <b>${signed(p.pred)}</b>${p.lo != null && p.hi != null ? `<br><small>likely ${signed(p.lo)} to ${signed(p.hi)}</small>` : ''}<br>${p.actual != null ? `actual <b>${signed(p.actual)}</b>` : p.div ? `diverted to <b>${esc(p.div)}</b>` : 'not landed'}</span></button></li>`).join('')}</ul>`;
}

// "under 1%" rather than "0%": the model never rules a hold out completely
function holdChance(prob) {
  return prob < 0.01 ? 'under 1%' : `${nf(prob * 100)}%`;
}

function feedText(it) {
  const c = `<b>${esc(it.c || it.i || '')}</b>`;
  switch (it.kind) {
    case 'landing': return [`${c} landed${it.rw ? ` on ${esc(it.rw)}` : ''}`, 'arr'];
    case 'takeoff': return [`${c} took off${it.rw ? ` from ${esc(it.rw)}` : ''}`, 'dep'];
    case 'hold_start': return [`${c} started holding${it.alt ? ` at ${nf(Math.round(it.alt / 100) * 100)} ft` : ''}${it.dist ? `, ${nf(it.dist)} NM out` : ''}`, 'hold'];
    case 'hold': return [`${c} held ${nf(it.min, 1)} min${it.laps ? `, ${it.laps} lap${it.laps === 1 ? '' : 's'}` : ''}`, 'hold'];
    case 'go_around': return [`${c} went around${it.rw ? ` on ${esc(it.rw)}` : ''}`, 'ink'];
    case 'touch_and_go': return [`${c} touch-and-go${it.rw ? ` on ${esc(it.rw)}` : ''}`, 'ink'];
    case 'suspected_diversion': return [`${c} left the approach${it.to ? ` for ${esc(it.to)}` : ''} (suspected diversion)`, 'ink'];
    case 'emergency_squawk': return [`${c} squawked ${esc(it.squawk || 'emergency')}`, 'crit'];
    case 'prediction': return [`${c} crossed 100 NM · predicted ${signed(it.pred)} min${it.lo != null && it.hi != null ? ` (likely ${signed(it.lo)} to ${signed(it.hi)})` : ''}`, ''];
    default: return [`${c} ${esc(it.kind)}`, ''];
  }
}

function feedRows(items) {
  if (!items.length) return '<p class="empty">Nothing yet.</p>';
  return `<ul class="list">${items.map(it => {
    const [txt, cls] = feedText(it);
    return `<li><button class="row" data-act="feed" data-i="${esc(it.i || '')}" data-c="${esc(it.c || '')}" data-s="${it.s}" data-k="${esc(it.kind)}">
      <span class="ic ${cls}"><svg viewBox="0 0 24 24">${ICON[it.kind] || ICON.prediction}</svg></span>
      <span class="main"><div class="t1" style="font-weight:450">${txt}</div></span>
      <span class="side">${hm(it.s)}</span></button></li>`;
  }).join('')}</ul>`;
}

function liveBanner() {
  if (App.liveKind === 'api' && App.liveSource?.direct) {
    const m = App.liveState?.state?.session_min ?? 0;
    const d = App.direct;
    const scope = d?.multi
      ? `the area around ${esc(App.focus.iata || App.focus.icao)} every 6 seconds and the rest of India in a sweep (${d.tilesOk.size} of ${d.tiles} areas answered so far)`
      : `the area around ${esc(App.focus.iata || App.focus.icao)} every 5 seconds`;
    const sw = App.airports.length ? `<span class="seg" role="group" aria-label="Live scope"><button class="btn ${d?.multi ? 'on' : ''}" data-act="scope" data-scope="india" aria-pressed="${!!d?.multi}">All India</button><button class="btn ${d?.multi ? '' : 'on'}" data-act="scope" data-scope="airport" aria-pressed="${!d?.multi}">This airport</button></span>` : '';
    return `<div class="banner live"><b>Live.</b> Real aircraft from ${esc(App.liveSource.name || 'ADS-B')}: ${scope}. Holds, landings, take-offs and go-arounds are detected in your browser from the moment you connected (${m} min ago), and what it sees updates the static data every 30 seconds. ${sw} <button class="btn" data-act="disconnect">Disconnect</button></div>`;
  }
  if (App.liveKind === 'sim' && canConnect()) {
    return `<div class="banner"><b>Recorded day.</b> The Chennai traffic replays ${esc(dateLabel(App.sim.day))} in step with the clock (${F.zone}). Other airports show static data. Press Connect for the aircraft flying right now across India. <button class="btn primary" data-act="connect">Connect live</button></div>`;
  }
  if (App.liveKind === 'sim') {
    const why = App.liveNote === 'unreachable' ? 'The live server is not answering right now (retrying every minute), so this' : 'This static copy';
    return `<div class="banner"><b>Simulated live.</b> ${why} replays ${esc(dateLabel(App.sim.day))} in step with the clock in Chennai (${F.zone}), through the same detectors and model as the live server.${App.liveNote ? '' : ' Real-time data needs the server (<code>hp serve --live adsblol</code>).'}</div>`;
  }
  if (App.liveKind === 'api' && App.liveSource?.kind === 'replay') {
    return `<div class="banner"><b>Simulated live.</b> This server replays a recorded day in step with the clock. Start it with <code>--live adsblol</code> for real-time data.</div>`;
  }
  if (App.liveKind === 'none') return '<div class="banner"><b>No live feed on this server.</b> Replays, insights and the model still work.</div>';
  return '';
}

function sectionHead(title, note) { return `<div class="ph"><h2>${title}</h2>${note ? `<small>${note}</small>` : ''}</div>`; }

function renderSel(T, frame, s) {
  const el = $('#sel');
  const icao = App.selected;
  if (!icao) { if (!el.hidden) { el.hidden = true; put(el, ''); } return; }
  const a = frame.find(x => x.i === icao);
  const pred = s.predsAt(T).find(p => (p.i && p.i === icao) || (a && p.c === a.c));
  const hold = s.holdsAt(T).find(h => h.i === icao);
  el.hidden = false;
  if (!a) {
    const cs = s.tracks?.get(icao)?.c || s.ac?.get(icao)?.anchor?.c || icao;
    put(el, `<div class="sel-h"><h3>${esc(cs)}</h3><span class="chip">Not in view</span><button class="x" data-act="unsel" aria-label="Clear selection">&times;</button></div><p class="sel-sub">This aircraft is outside the area or between positions right now.</p>`);
    return;
  }
  let vr = a.vr;
  if (vr == null && App.replay) {
    const tr = App.replay.tl.tracks.get(icao);
    const p0 = tr && App.replay.tl.sample(tr, T - 30);
    if (p0 && p0.alt != null && a.alt != null) vr = (a.alt - p0.alt) * 2;
  }
  const prof = s.profile(icao, T).filter(p => p[1] != null);
  const facts = `<div class="facts">
    <div><b>${a.ph === PH.GROUND ? 'Ground' : a.alt == null ? '–' : `${nf(Math.round(a.alt / 100) * 100)} ft`}</b><span>Altitude</span></div>
    <div><b>${a.gs == null ? '–' : `${nf(a.gs)} kt`}</b><span>Ground speed</span></div>
    <div><b>${a.trk == null ? '–' : `${String(Math.round(a.trk) % 360).padStart(3, '0')}°`}</b><span>Track</span></div>
    <div><b>${vrText(vr, a.ph)}</b><span>ft/min</span></div></div>`;
  const predLine = pred ? `<p class="pred">Model at 100 NM (${hm(pred.ts)}): <b>${signed(pred.pred)} min</b> extra${pred.prob != null ? `, ${holdChance(pred.prob)} chance of holding` : ''}${pred.actual != null ? ` · actual <b>${signed(pred.actual)} min</b>` : pred.div ? ` · diverted to <b>${esc(pred.div)}</b>` : ''}.</p>` : '';
  const holdLine = hold ? `<p class="pred">Holding since ${hm(hold.s)} (${nf((T - hold.s) / 60)} min)${hold.alt ? `, around ${nf(Math.round(hold.alt / 100) * 100)} ft` : ''}.</p>` : '';
  put(el, `<div class="sel-h"><h3>${esc(a.c || a.i)}</h3><span class="chip ${PHASE_CLS[a.ph]}">${PHASE[a.ph]}</span><button class="x" data-act="unsel" aria-label="Clear selection">&times;</button></div>
    <p class="sel-sub">${[flightNo(a.c), a.a || airlineOf(a.c), typeName(a.t), a.ap && X ? `near ${X.aptLabel(a.ap)}` : dirWord(a.lat, a.lon)].filter(Boolean).map(esc).join(' · ')}</p>${facts}${spark(prof, T)}${holdLine}${predLine}`);
}

function vrText(vr, ph) {
  if (vr == null || ph === PH.GROUND) return '–';
  const r = Math.round(vr / 50) * 50;
  return r === 0 ? '0' : `${r > 0 ? '+' : '−'}${nf(Math.abs(r))}`;
}

function spark(prof, T) {
  if (prof.length < 3) return '';
  const W = 320, H = 44, t0 = prof[0][0], t1 = Math.max(T, prof[prof.length - 1][0]);
  const amax = Math.max(1000, ...prof.map(p => p[1]));
  const x = t => ((t - t0) / Math.max(1, t1 - t0)) * (W - 2) + 1, y = v => H - 2 - (v / amax) * (H - 6);
  const line = prof.map((p, k) => `${k ? 'L' : 'M'}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join('');
  const area = `${line}L${x(prof[prof.length - 1][0]).toFixed(1)},${H - 2}L${x(prof[0][0]).toFixed(1)},${H - 2}Z`;
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Altitude from ${hm(t0)} to ${hm(t1)}, up to ${nf(amax)} ft">
    <path class="a" d="${area}"/><path class="l" d="${line}" vector-effect="non-scaling-stroke"/><line x1="0" x2="${W}" y1="${H - 2}" y2="${H - 2}" vector-effect="non-scaling-stroke"/></svg>
    <div class="spark-x"><span>${hm(t0)}</span><span>altitude, max ${nf(Math.round(amax / 100) * 100)} ft</span><span>${hm(t1)}</span></div>`;
}

function renderLivePanel(T, frame, s) {
  const el = $('#panel-live');
  const apt = App.focus;
  if (!X || !apt) { put(el, liveBanner() || '<p class="empty">Connecting…</p>'); return; }
  const filt = filterSection(frame);
  const direct = !!App.liveSource?.direct;
  const covered = s && X.liveCovers(apt);
  if (covered && !direct) { // the original Chennai view: simulated day or a HoldingPattern server
    const k = s.kpisAt(T, frame);
    put(el, `${liveBanner()}${filt}${X.header(apt, true)}
      <section>${sectionHead('Right now', `${hms(T)} ${F.zone}`)}${kpiTiles(k)}</section>
      <section class="card">${sectionHead('Holding now')}${holdRows(s.holdsAt(T), T)}</section>
      ${X.trafficOnly(apt, T, frame, s)}
      <section class="card">${sectionHead('Arrivals · predicted extra time', 'minutes')}${predRows(s.predsAt(T))}</section>
      <section class="card">${sectionHead('Feed')}${feedRows(s.feedAt(T, 30))}</section>
      ${X.indiaHolds(null)}${X.reference(apt)}`);
    return;
  }
  if (covered) { // live in the browser: any airport
    const holds = s.holdsAt(T).filter(h => !h.apt || h.apt === apt.icao);
    const feed = s.feedAt(T, 120).filter(it => !it.apt || it.apt === apt.icao).slice(0, 30);
    put(el, `${liveBanner()}${filt}${X.airportPanel(apt, T, frame, s)}
      <section class="card">${sectionHead('Holding now', esc(apt.iata || apt.icao))}${holdRows(holds, T)}</section>
      <section class="card">${sectionHead('Feed', esc(apt.iata || apt.icao))}${feedRows(feed)}</section>
      ${X.indiaHolds(s)}${X.reference(apt)}`);
    return;
  }
  put(el, `${liveBanner()}${filt}${X.airportPanel(apt, T, frame, null)}${X.indiaHolds(direct ? s : null)}${X.reference(apt)}`);
}

function featuredCards() {
  return App.meta.featured.map(f => `<button class="feat ${App.replay?.id === f.id ? 'on' : ''}" data-act="featured" data-id="${esc(f.id)}">
    <span class="d">${esc(dateLabel(f.date))} · ${hm(f.start)}–${hm(f.end)}</span><h3>${esc(f.title)}</h3><p>${esc(f.blurb)}</p></button>`).join('');
}

function dayButtons() {
  const days = App.meta.days || [];
  if (!days.length) return '<p class="empty">No recorded days.</p>';
  return `<div class="days">${days.map(d => `<button class="day ${App.replay?.kind === 'day' && App.replay.date === d.date ? 'on' : ''}" data-act="day" data-date="${d.date}">
    <b>${esc(dateLabel(d.date))}</b><span>${nf(d.arrivals)} arrivals</span><span>${d.holds} hold${d.holds === 1 ? '' : 's'}${d.go_arounds ? ` · ${d.go_arounds} GA` : ''}</span></button>`).join('')}</div>`;
}

function renderReplaysList(force) {
  const el = $('#panel-replays');
  if (!App.meta) return;
  if (force) panelCache.delete(el);
  const r = App.replay;
  let head = '';
  if (r) {
    const evs = r.tl.events.filter(e => e.type !== 'emergency_squawk');
    const oos = App.meta.model?.train_period ? r.tl.start > isoTs(App.meta.model.train_period[1]) : null;
    head = `<section class="card"><p class="eyebrow">${r.kind === 'featured' ? 'Featured replay' : 'Day replay'} · ${esc(dateLabel(localDate(r.tl.start)))}</p>
      <h2 style="margin:0 0 4px">${esc(r.title)}</h2>${r.blurb ? `<p class="note">${esc(r.blurb)}</p>` : ''}
      ${r.tl.preds.length ? `<p class="note" style="margin-top:6px">Predictions come from the model trained on ${trainLabel()}; ${oos ? 'this replay is after that, so they are out-of-sample.' : 'this replay falls inside the training period, so treat them as in-sample.'}</p>` : ''}
      ${evs.length ? `<div style="margin-top:10px">${sectionHead('Jump to', `${evs.length} event${evs.length === 1 ? '' : 's'}`)}<ul class="list">${evs.map(e => {
        const [txt, cls] = feedText(e.type === 'hold' ? { kind: 'hold', c: e.c, min: e.min, laps: e.laps } : { kind: e.type, c: e.c, rw: e.rw, to: e.to });
        return `<li><button class="row" data-act="jump" data-s="${e.s}" data-i="${esc(e.i)}" data-k="${esc(e.type)}"><span class="ic ${cls}"><svg viewBox="0 0 24 24">${ICON[e.type] || ICON.prediction}</svg></span><span class="main"><div class="t1" style="font-weight:450">${txt}</div></span><span class="side">${hm(e.s)}</span></button></li>`;
      }).join('')}</ul></div>` : ''}</section>
      <section id="replay-live"></section>`;
  }
  put(el, `${head}
    <section>${sectionHead(r ? 'More replays' : 'Featured replays', periodLabel())}${featuredCards()}</section>
    <section>${sectionHead('Any recorded day', 'whole day, 00:00–24:00')}${dayButtons()}</section>`);
}

function renderReplayLive(T, frame) {
  const el = $('#replay-live');
  if (!el || !App.replay) return;
  const s = App.replay.tl;
  const html = `<section>${sectionHead('At this moment', `${hm(T)} ${F.zone}`)}${kpiTiles(s.kpisAt(T, frame))}</section>
    <section class="card" style="margin-top:14px">${sectionHead('Holding now')}${holdRows(s.holdsAt(T), T)}</section>
    ${s.preds.length ? `<section class="card" style="margin-top:14px">${sectionHead('Arrivals · predicted extra time', 'minutes')}${predRows(s.predsAt(T))}</section>` : ''}
    <section class="card" style="margin-top:14px">${sectionHead('Feed')}${feedRows(s.feedAt(T, 20))}</section>`;
  put(el, html);
}

// ------------------------------------------------------------------ panel interactions
function selectByCallsign(c, i) {
  const s = source();
  if (i && s && (s.tracks?.has(i) || s.ac?.has(i))) return i;
  if (c && s?.byCallsign) return s.byCallsign.get(c) || null;
  if (c && s?.ac) { for (const st of s.ac.values()) if (st.anchor.c === c) return st.anchor.i; }
  return i || null;
}

function onPanelClick(e) {
  const b = e.target.closest('[data-act]');
  if (!b) return;
  const act = b.dataset.act;
  if (act === 'connect') { connectDirect(); return; }
  if (act === 'disconnect') { disconnectDirect(); return; }
  if (act === 'scope') { setScope(b.dataset.scope); return; }
  if (act === 'chart') { openChart(b.dataset.tab || 'approach'); return; }
  if (act === 'fit-apt') { App.map.flyTo(App.focus.lat, App.focus.lon, App.map.w < 600 ? 30 : 45); return; }
  if (act === 'filter') { setFilter({ kind: b.dataset.kind, code: b.dataset.code }); return; }
  if (act === 'clear-filter') { setFilter(null); return; }
  if (act === 'clear-store') { App.store.clearLocal(); toast('Saved live data cleared; showing the published snapshot.'); renderAbout(); return; }
  if (act === 'apt') { const a = aptFrom(b.dataset.apt); if (a) { if (App.view !== 'live') setView('live'); focusAirport(a); } return; }
  if (act === 'hold') { showRecordedHold(b.dataset.apt, b.dataset.c, +b.dataset.s); return; }
  if (act === 'sel' && b.dataset.apt && App.focus?.icao !== b.dataset.apt) { const a = aptFrom(b.dataset.apt); if (a) focusAirport(a, { fly: false }); }
  if (act === 'unsel') { App.selected = null; App.highlight = null; if (App.replay) App.replay.focusCleared = true; return; }
  if (act === 'featured') { openReplay({ kind: 'featured', id: b.dataset.id }); return; }
  if (act === 'day') { openReplay({ kind: 'day', date: b.dataset.date }); return; }
  if (act === 'replay-at') { openReplay({ kind: 'day', date: localDate(+b.dataset.s), t: +b.dataset.s - 300, focus: b.dataset.c }); return; }
  if (act === 'jump' && App.replay) {
    App.replay.T = Math.max(App.replay.tl.start, +b.dataset.s - (b.dataset.k === 'hold' ? 60 : 240));
    App.selected = b.dataset.i || null;
    const ev = App.replay.tl.events.find(x => x.i === b.dataset.i && Math.abs(x.s - +b.dataset.s) < 1);
    showEvent(ev);
    return;
  }
  const icao = selectByCallsign(b.dataset.c, b.dataset.i);
  App.selected = icao;
  if (act === 'feed') {
    const s = source();
    const pool = s?.events || (s?.feed || []).map(x => ({ ...x, type: x.kind }));
    const ev = pool.find(x => x.i === b.dataset.i && Math.abs(x.s - +b.dataset.s) < 1 && (x.path || x.lat != null));
    if (ev) showEvent(ev);
  }
  const s = source();
  const a = s && s.frame(nowT()).find(x => x.i === icao);
  if (a) App.map.centerOn(a.lat, a.lon);
}

function showRecordedHold(icao, c, s) {
  const apt = aptFrom(icao);
  if (App.view !== 'live') setView('live');
  if (apt && apt !== App.focus) focusAirport(apt, { fly: false });
  const x = App.store.holds().find(h => h.apt === icao && h.c === c && Math.abs(h.s - s) < 1);
  if (x?.path?.length > 1) App.highlight = { pts: x.path, color: 'hold', width: 3, alpha: 0.85 };
  const lat = x?.lat ?? x?.path?.[0]?.[0] ?? apt?.lat, lon = x?.lon ?? x?.path?.[0]?.[1] ?? apt?.lon;
  if (lat != null) App.map.flyTo(lat, lon, 25);
  App.selected = null;
}

// ------------------------------------------------------------------ approach chart, navaids and routes dialog
function openChart(tab) {
  const dlg = $('#chart');
  if (!X || !App.focus) return;
  dlg.dataset.tab = tab;
  dlg.innerHTML = X.chartHTML(App.focus, tab);
  if (!dlg.open) { if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', ''); }
}
function closeChart() { const dlg = $('#chart'); if (dlg.close) dlg.close(); else dlg.removeAttribute('open'); }

function showEvent(ev) {
  if (!ev) return;
  if (ev.path?.length) {
    App.highlight = { pts: ev.path.map(p => [p[0], p[1]]), color: ev.type === 'hold' ? 'hold' : 'ink', dash: ev.type === 'suspected_diversion' ? [6, 5] : null, width: 3, alpha: 0.55 };
    const mid = ev.path[Math.floor(ev.path.length / 2)];
    App.map.centerOn(mid[0], mid[1]);
  } else if (ev.lat != null) {
    App.highlight = { pts: [[ev.lat, ev.lon], [ev.lat, ev.lon]], marker: [ev.lat, ev.lon], color: 'ink' };
    App.map.centerOn(ev.lat, ev.lon, 3);
  }
}

// ------------------------------------------------------------------ insights page
async function renderInsights() {
  const el = $('#page-insights');
  if (App.summary === null) {
    el.innerHTML = '<div class="wrap"><p class="empty">Loading insights…</p></div>';
    try { App.summary = await getJSON(paths.summary()); } catch (e) { el.innerHTML = '<div class="wrap"><p class="empty">Insights are not available.</p></div>'; App.summary = undefined; return; }
  }
  const S = App.summary;
  if (!S || el.dataset.done) return;
  const k = S.k, md = S.map_data || { holds: [], go_arounds: [], diversions: [] };
  const replayBtn = (s, c) => `<button class="btn" data-act="replay-at" data-s="${s}" data-c="${esc(c)}" aria-label="Replay ${esc(c)} at ${hm(s)}">▶ Replay</button>`;
  const holds = [...md.holds].sort((a, b) => b.min - a.min).slice(0, 15);
  el.innerHTML = `<div class="wrap">
    <p class="eyebrow">Insights · ${esc(S.period)}</p>
    <h1>${nf(k.holds)} holds and ${nf(k.hold_min)} minutes of circling over Chennai</h1>
    <p class="lede">${nf(k.arrivals)} arrivals and ${nf(k.departures)} departures in ${k.n_days} days. The median arrival needed ${nf(k.median_add, 1)} extra minutes between 100 NM and touchdown; one in ten needed more than ${nf(k.p90_add, 1)}. Runway ${esc(k.runway_main)} handled ${nf(k.runway_main_share)}% of landings.</p>
    <div class="grid g4">
      <div class="tile"><div class="label">Arrivals</div><div class="fig">${nf(k.arrivals)}</div><div class="sub">${nf(k.departures)} departures</div></div>
      <div class="tile"><div class="label">Holding patterns</div><div class="fig">${nf(k.holds)}</div><div class="sub">${nf(k.flights_held)} flights held</div></div>
      <div class="tile"><div class="label">Time holding</div><div class="fig">${nf(k.hold_min)}<small>min</small></div><div class="sub">${nf(k.fuel_t, 1)} t fuel · ${nf(k.co2_t, 1)} t CO₂</div></div>
      <div class="tile"><div class="label">Go-arounds · diversions</div><div class="fig">${nf(k.go_arounds)} · ${nf(k.diversions)}</div><div class="sub">${md.diversions.length === 1 ? `${esc(md.diversions[0].c)} diverted${md.diversions[0].to ? ` to ${esc(md.diversions[0].to)}` : ''}` : `${nf(k.go_arounds)} go-arounds, ${nf(k.diversions)} suspected diversions`}</div></div>
    </div>
    <section class="card" style="margin-top:14px">
      <h2>Where aircraft held</h2>
      <p class="sub">Every holding pattern flown by traffic for ${esc(App.meta.airport.iata)}, plus go-arounds and suspected diversions. Rings at 40 and 100 NM. Hover a track for details, or open a replay from the tables below.</p>
      <ul class="legend" style="margin-bottom:10px"><li><i class="k-hold"></i>Holding pattern (${nf(k.holds)})</li><li><i style="background:var(--ink)"></i>Go-around (${nf(k.go_arounds)})</li><li><i style="background:var(--ink-2)"></i>Suspected diversion (${nf(k.diversions)})</li></ul>
      <div class="imap map-desk">${S.chart_map}</div><div class="imap map-mob">${S.chart_map_mobile}</div>
    </section>
    <div class="grid g2">
      <section class="card"><h2>Holding minutes per day</h2><p class="sub">Total time in holding patterns, UTC days</p>${S.chart_hold_daily}</section>
      <section class="card"><h2>Median extra arrival time per day</h2><p class="sub">Minutes beyond the unimpeded transit from 100 NM to touchdown</p>${S.chart_add_daily}</section>
      <section class="card"><h2>Extra arrival time by hour</h2><p class="sub">Median, by the hour (${F.zone}) the flight crossed 100 NM. Worst hour: ${String(S.worst_hour).padStart(2, '0')}:00</p>${S.chart_hour}</section>
      <section class="card"><h2>Holding by airline</h2><p class="sub">Total holding minutes, top airlines</p>${S.chart_airlines}</section>
    </div>
    ${turnaroundSection(S.turnaround)}
    <section class="card" style="margin-top:14px"><h2>Longest holds</h2><p class="sub">Top ${holds.length} by duration. Fuel from OpenAP at 90% of maximum landing weight.</p>
      <div class="tbl"><table><thead><tr><th>When (${F.zone})</th><th>Flight</th><th>Type</th><th>Minutes</th><th>Laps</th><th>Altitude</th><th>Distance</th><th>Fuel</th><th></th></tr></thead><tbody>
      ${holds.map(h => `<tr><td>${dayLabel(h.s)} ${hm(h.s)}</td><td><b>${esc(h.c)}</b><br><span class="note">${esc(h.a || '')}</span></td><td>${esc(h.t || '')}</td><td>${nf(h.min, 1)}</td><td>${h.laps ?? '–'}</td><td>${h.alt ? nf(h.alt) + ' ft' : '–'}</td><td>${nf(h.dist)} NM</td><td>${h.fuel ? nf(h.fuel) + ' kg' : '–'}</td><td>${replayBtn(h.s, h.c)}</td></tr>`).join('')}
      </tbody></table></div></section>
    <div class="grid g2">
      <section class="card"><h2>Go-arounds</h2><p class="sub">Descended below 1,200 ft near a runway at approach speed, then climbed away without landing</p>
        <div class="tbl"><table><thead><tr><th>When</th><th>Flight</th><th>Runway</th><th></th></tr></thead><tbody>
        ${md.go_arounds.map(g => `<tr><td>${dayLabel(g.s)} ${hm(g.s)}</td><td><b>${esc(g.c)}</b> <span class="note">${esc(g.t || '')}${g.kind === 'touch_and_go' ? ' · touch-and-go' : ''}</span></td><td>${esc(g.rw || '–')}</td><td>${replayBtn(g.s, g.c)}</td></tr>`).join('') || '<tr><td colspan="4" class="note">None</td></tr>'}
        </tbody></table></div></section>
      <section class="card"><h2>Suspected diversions</h2><p class="sub">Set up for ${esc(App.meta.airport.iata)}, then left without landing</p>
        <div class="tbl"><table><thead><tr><th>When</th><th>Flight</th><th>To</th><th></th></tr></thead><tbody>
        ${md.diversions.map(d => `<tr><td>${dayLabel(d.s)} ${hm(d.s)}</td><td><b>${esc(d.c)}</b> <span class="note">${esc(d.t || '')}</span></td><td>${esc(d.to || '?')}</td><td>${replayBtn(d.s, d.c)}</td></tr>`).join('') || '<tr><td colspan="4" class="note">None</td></tr>'}
        </tbody></table></div></section>
    </div>
    <p class="note" style="margin-top:18px">${esc(App.meta.attribution)}</p>
  </div>`;
  el.dataset.done = '1';
  bindChartTips(el);
}

/** Insights: how long aircraft stay on the ground between landing and their next take-off, per airline. */
function turnaroundSection(t) {
  if (!t || !t.n_turns) return '';
  const code = esc(App.meta.airport.iata);
  const rows = (t.by_airline || []).slice(0, 15).map(r => `<tr><td><b>${esc(r.airline || '–')}</b></td><td>${nf(r.n_turns)}</td><td><b>${nf(r.median_min)}</b> min</td><td>${nf(r.p25_min)}–${nf(r.p75_min)} min</td><td>${nf(r.pairing_rate * 100)}%</td></tr>`).join('');
  const types = (t.by_type || []).slice(0, 8).map(r => `${esc(r.typecode)} ${nf(r.median_min)} min`).join(' · ');
  return `<section class="card" style="margin-top:14px"><h2>Turnaround at ${code}</h2>
    <p class="sub">Minutes on the ground between landing and the same aircraft's next take-off from ${code} (matched by its ICAO transponder address, within 6 hours). ${nf(t.pairing_rate * 100)}% of ${nf(t.n_landings)} landings were matched; the rest stayed longer or their departure was not seen. Median ${nf(t.median_min)} min, middle half ${nf(t.p25_min)}–${nf(t.p75_min)} min.</p>
    ${rows ? `<div class="tbl"><table><thead><tr><th>Airline</th><th>Turnarounds</th><th>Median</th><th>Middle half</th><th>Landings matched</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="note">No airline has 10 turnarounds in this period yet.</p>'}
    ${types ? `<p class="note" style="margin-top:8px">Median by aircraft type: ${types}</p>` : ''}</section>`;
}

/** Model page: the turnaround forecast against its baseline. */
function turnaroundCard(m) {
  const t = m.turnaround;
  if (!t || !t.turnaround) return '';
  const code = esc(App.meta.airport.iata);
  const ta = t.turnaround, nx = t.next_takeoff_from_100nm || {}, dp = t.departs_within_6h, ab = t.ablation_recent_medians;
  const rows = [
    ['Minutes on the ground (MAE)', `<b>${nf(ta.model_mae_min, 1)}</b> min`, `${nf(ta.baseline_mae_min, 1)} min for the median per airline and type (${nf(ta.improvement_pct)}% better); ${nf(t.n_test_turns)} test turnarounds`],
    ['Next take-off time, forecast at 100 NM (MAE)', `<b>${nf(nx.model_mae_min, 1)}</b> min`, `${nf(nx.baseline_mae_min, 1)} min for unimpeded time + median delay + median turnaround`],
  ];
  if (dp) rows.push(['Takes off again within 6 hours? (ROC AUC)', `<b>${nf(dp.auc, 2)}</b>`, `Brier ${nf(dp.brier, 3)}; ${nf(dp.base_rate * 100)}% of landings are matched in training`]);
  rows.push(['Landings matched to a take-off', `<b>${nf(t.pairing.pairing_rate * 100, 1)}%</b>`, `${nf(t.pairing.n_paired)} of ${nf(t.pairing.n_landings)}; median turnaround ${nf(t.pairing.median_min)} min`]);
  if (ab) rows.push(['Adding recent turnaround medians', `${nf(ab.model_mae_min, 1)} min`, `against ${nf(ab.without_mae_min, 1)} min without them, so the deployed model leaves them out`]);
  const per = (t.by_airline || []).slice(0, 6).map(r => `<tr><td>${esc(r.airline)}</td><td>${nf(r.n)}</td><td><b>${nf(r.model_mae_min, 1)}</b></td><td>${nf(r.baseline_mae_min, 1)}</td></tr>`).join('');
  return `<section class="card" style="margin-top:14px"><h2>When will it take off again?</h2><p class="sub">At 100 NM the model also forecasts when the same aircraft will next take off from ${code}: its expected landing plus a forecast of the time on the ground, from the forecast delay, airline, aircraft type and the time and weekday of landing. Scored on the test period.</p>
    <div class="grid g2"><div class="tbl"><table><tbody>${rows.map(r => `<tr><td>${r[0]}</td><td>${r[1]}</td><td class="note">${r[2]}</td></tr>`).join('')}</tbody></table></div>
    ${per ? `<div class="tbl"><table><thead><tr><th>Airline</th><th>Test turnarounds</th><th>Model MAE (min)</th><th>Baseline MAE (min)</th></tr></thead><tbody>${per}</tbody></table></div>` : ''}</div></section>`;
}

// ------------------------------------------------------------------ model page
async function renderModel() {
  const el = $('#page-model');
  if (App.model === null) {
    el.innerHTML = '<div class="wrap"><p class="empty">Loading model…</p></div>';
    try { App.model = await getJSON(paths.model()); } catch (e) { App.model = { available: false }; }
  }
  const M = App.model;
  if (!M.available) { el.innerHTML = '<div class="wrap"><h1>Model</h1><p class="lede">No trained model in this build. Run <code>hp train</code>.</p></div>'; return; }
  if (!el.dataset.done) {
    const m = M.metrics;
    const best = Math.min(m.baseline_median.mae_min, m.baseline_hour_of_day.mae_min);
    const imp = M.importance || [];
    const maxImp = Math.max(...imp.map(x => x.value), 0.01);
    el.innerHTML = `<div class="wrap">
      <p class="eyebrow">Model</p>
      <h1>Predicting the delay before it happens</h1>
      <p class="lede">When an arrival crosses 100 NM, a gradient-boosted model estimates how many extra minutes it will need to reach the runway, and the chance it will hold, using only what is known at that moment: traffic already inbound, recent delays, runway in use, entry direction, aircraft size and time of day.</p>
      <div class="grid g4">
        <div class="tile"><div class="label">Mean absolute error</div><div class="fig">${nf(m.model.mae_min, 2)}<small>min</small></div><div class="sub">on ${nf(m.n_test)} later arrivals</div></div>
        <div class="tile"><div class="label">Best simple baseline</div><div class="fig">${nf(best, 2)}<small>min</small></div><div class="sub">median by hour of day</div></div>
        <div class="tile"><div class="label">Improvement</div><div class="fig">${nf(m.mae_improvement_vs_best_baseline_pct)}<small>%</small></div><div class="sub">lower error than the baseline</div></div>
        <div class="tile"><div class="label">Will it hold? (ROC AUC)</div><div class="fig">${nf(m.hold_classifier?.roc_auc, 2)}</div><div class="sub">${nf(m.hold_classifier?.test_positives)} holds in the test weeks</div></div>
      </div>
      <div class="grid g2">
        <section class="card"><h2>Error against baselines</h2><p class="sub">Trained on ${nf(m.n_train)} arrivals (${rangeLabel(isoTs(m.train_period[0]), isoTs(m.train_period[1]))}), tested on the next ${nf(m.n_test)} (${rangeLabel(isoTs(m.test_period[0]), isoTs(m.test_period[1]))}). Time-based split, so the test days were never seen in training.</p>${M.chart || ''}</section>
        <section class="card"><h2>What drives the prediction</h2><p class="sub">Extra minutes of error when the input is shuffled (permutation importance)</p>
          <ul class="imp">${imp.map(x => `<li><span>${esc(x.label)}</span><span class="v">${nf(x.value, 2)} min</span><div class="bar"><i style="width:${(x.value / maxImp) * 100}%"></i></div></li>`).join('')}</ul></section>
      </div>
      ${rollingCards(m)}
      ${forecastCard(m)}
      ${turnaroundCard(m)}
      <section class="card" style="margin-top:14px"><h2>Predicted against actual</h2><p class="sub">Each dot is one test arrival. On the dashed line the prediction was exact; hover or tap a dot.</p>${scatter(M.test_predictions || [])}</section>
      <section class="card" style="margin-top:14px"><h2>Live scoreboard</h2><p class="sub">Predictions made in this session whose flight has landed</p><div id="scoreboard"></div></section>
      <p class="note" style="margin-top:18px">${m.weather_features ? `Weather comes from the Chennai METAR (wind, gusts, visibility, cloud base, rain, thunderstorm, haze, crosswind on the runway in use), the latest report no more than 3 hours old${m.metar_coverage != null ? `, available for ${nf(m.metar_coverage * 100)}% of arrivals` : ''}. ` : 'Weather (METAR) was not available for training, so the model sees fog and storms only through their effect on traffic. '}Model trained ${esc(String(m.trained_at || '').slice(0, 10))}.</p>
    </div>`;
    el.dataset.done = '1';
    bindChartTips(el);
    bindScatter(el);
  }
  renderScoreboard();
}

// Week-by-week (rolling-origin) results, the weather ablation and wet against dry hours, from metrics.json.
function rollingCards(m) {
  const R = m.rolling;
  if (!R || !R.summary) return '';
  const S = R.summary, ab = R.ablation, by = R.by_weather || {};
  const weekLabel = w => rangeLabel(isoTs(w.start), isoTs(w.end) - 1);
  const rows = R.weeks.map(w => w.skipped
    ? `<tr><td>${weekLabel(w)}</td><td colspan="5">${esc(w.skipped)}</td></tr>`
    : `<tr><td>${weekLabel(w)}</td><td>${nf(w.n_test)}</td><td><b>${nf(w.model_mae_min, 2)}</b></td><td>${nf(w.baseline_hour_of_day_mae_min, 2)}</td><td>${nf(w.baseline_median_mae_min, 2)}</td><td>${w.model_without_weather_mae_min != null ? nf(w.model_without_weather_mae_min, 2) : '–'}</td></tr>`).join('');
  const wx = ['wet', 'dry', 'unknown'].filter(k => by[k]);
  const wxName = { wet: 'Rain or thunderstorm', dry: 'Dry', unknown: 'No METAR' };
  const gain = ab ? ab.weather_gain_min : null;
  const gainText = gain == null ? '' : Math.abs(gain) < 0.02
    ? `Taking the weather inputs away changes the error by ${nf(Math.abs(gain), 3)} min, so far the traffic inputs already carry most of what the weather does.`
    : gain > 0 ? `Without the weather inputs the error rises by ${nf(gain, 2)} min.` : `Without the weather inputs the error is ${nf(-gain, 2)} min lower, so weather does not help yet.`;
  return `<div class="grid g2" style="margin-top:14px">
    <section class="card"><h2>Week by week</h2><p class="sub">For each week the model is trained only on the arrivals before it, then tested on that week. Mean absolute error in minutes. The model beats the best baseline in ${nf(S.weeks_model_beats_best_baseline)} of ${nf(S.weeks_scored)} weeks, ${nf(S.improvement_vs_best_baseline_pct)}% lower error over all ${nf(S.n_test)} test arrivals.</p>
      <div class="tbl"><table><thead><tr><th>Test week</th><th>Arrivals</th><th>Model</th><th>Hour median</th><th>Median</th><th>No weather</th></tr></thead><tbody>${rows}
      <tr><td><b>All weeks</b></td><td>${nf(S.n_test)}</td><td><b>${nf(S.model_mae_min, 2)}</b></td><td>${nf(S.baseline_hour_of_day_mae_min, 2)}</td><td>${nf(S.baseline_median_mae_min, 2)}</td><td>${ab ? nf(ab.model_without_weather_mae_min, 2) : '–'}</td></tr></tbody></table></div>
      ${S.hold_roc_auc != null ? `<p class="note" style="margin-top:8px">Will it hold? ROC AUC ${nf(S.hold_roc_auc, 2)} over the same weeks (${nf(S.test_holds)} holding arrivals).</p>` : ''}</section>
    ${wx.length ? `<section class="card"><h2>Does weather matter?</h2><p class="sub">The same weeks, split by the latest METAR when the flight crossed 100 NM. ${gainText}</p>
      <div class="tbl"><table><thead><tr><th>Weather</th><th>Arrivals</th><th>Average extra min</th><th>Model</th><th>No weather</th><th>Hour median</th></tr></thead><tbody>
      ${wx.map(k => `<tr><td>${wxName[k]}</td><td>${nf(by[k].n)}</td><td>${nf(by[k].mean_actual_min, 1)}</td><td><b>${nf(by[k].model_mae_min, 2)}</b></td><td>${nf(by[k].model_without_weather_mae_min, 2)}</td><td>${nf(by[k].baseline_hour_of_day_mae_min, 2)}</td></tr>`).join('')}</tbody></table></div>
      <p class="note" style="margin-top:8px">“Thunderstorm” includes a report of towering cumulus or cumulonimbus cloud near the airport.</p></section>` : ''}
  </div>`;
}

// The rest of a forecast: the 80% range, the hold chance (calibration), expected holding, reasons and fuel.
function forecastCard(m) {
  const R = m.rolling || {};
  const fr = R.forecast_range || m.forecast_range, hold = R.hold || m.hold_classifier, hm = R.hold_minutes || m.hold_minutes;
  if (!fr && !(hold && hold.calibration)) return '';
  const src = R.forecast_range ? `the ${nf(R.summary?.weeks_scored)} rolling test weeks` : 'the test period';
  const rows = [];
  if (fr) rows.push(['Actual inside the “likely” range', `<b>${nf(fr.coverage_p10_p90 * 100)}%</b>`, `aim 75–85% (an 80% range); ${nf(fr.below_p10 * 100)}% came in under, ${nf(fr.above_p90 * 100)}% over; range ${nf(fr.mean_width_min, 1)} min wide on average`]);
  if (hold && hold.roc_auc != null) rows.push(['Will it hold? (ROC AUC)', `<b>${nf(hold.roc_auc, 2)}</b>`, `${nf(hold.test_positives)} holding arrivals of ${nf(hold.n)}`]);
  if (hold && hold.brier != null) rows.push(['Hold chance (Brier score)', `<b>${nf(hold.brier, 4)}</b>`, `${nf(hold.brier_base_rate, 4)} for always forecasting the usual hold rate${hold.brier_skill != null ? ` (${nf(hold.brier_skill * 100)}% better)` : ''}`]);
  if (hm) rows.push(['Expected holding minutes (MAE)', `<b>${nf(hm.mae_min, 2)}</b> min`, `${nf(hm.baseline_mean_mae_min, 2)} min for the average; ${nf(hm.mean_actual_min, 2)} min held per arrival on average`]);
  const reg = m.regressors || {}, ex = m.explanations || {};
  if (reg.lightgbm) rows.push(['Reasons (LightGBM twin, MAE)', `<b>${nf(reg.lightgbm.mae_min, 2)}</b> min`, `main model (${m.main_regressor === 'lightgbm' ? 'LightGBM' : 'gradient boosting'}) ${nf(m.model.mae_min, 2)} min; the reasons add up to the twin's forecast exactly${ex.max_additivity_error != null ? ` (largest gap ${ex.max_additivity_error.toExponential(0)} min)` : ''}`]);
  const fuel = m.fuel;
  if (fuel && fuel.default_kg_min) rows.push(['Holding fuel flow', `<b>${nf(fuel.default_kg_min, 1)}</b> kg/min`, `measured over ${nf(fuel.holds_used)} real holds; per type for ${esc((fuel.measured_types || []).join(', '))}, OpenAP for the rest. CO₂ = 3.16 × fuel`]);
  const cal = (hold && hold.calibration) || [];
  const calRows = cal.filter(c => c.n >= 5).map(c => `<tr><td>${nf(c.bin[0] * 100)}–${nf(c.bin[1] * 100)}%</td><td>${nf(c.n)}</td><td>${nf(c.mean_forecast * 100, 1)}%</td><td>${nf(c.observed * 100, 1)}%</td></tr>`).join('');
  return `<section class="card" style="margin-top:14px"><h2>How good is the whole forecast?</h2><p class="sub">Each arrival gets a likely range, a chance of holding, the expected holding minutes, fuel and CO₂, and the three inputs that moved its forecast most. Scored on ${src}.</p>
    <div class="grid g2"><div class="tbl"><table><tbody>${rows.map(r => `<tr><td>${r[0]}</td><td>${r[1]}</td><td class="note">${r[2]}</td></tr>`).join('')}</tbody></table></div>
    ${calRows ? `<div class="tbl"><table><thead><tr><th>Forecast chance of holding</th><th>Arrivals</th><th>Average forecast</th><th>Really held</th></tr></thead><tbody>${calRows}</tbody></table><p class="note" style="margin-top:8px">When the forecast says 25%, about a quarter of those arrivals should hold. Bins with fewer than 5 arrivals are left out.</p></div>` : ''}</div></section>`;
}

// ------------------------------------------------------------------ arrivals board
// Every arrival forecast at 100 NM: the likely extra minutes and range, the chance of holding, the top reasons, then
// the actual extra time and the error once it lands. Works with every feed: Connect live (forecasts made in this
// browser), a HoldingPattern server, the simulated day and replays.
function renderArrivals() {
  const el = $('#page-arrivals');
  const s = source(), T = nowT();
  const preds = s && s.predsAt ? s.predsAt(T) : [];
  const done = preds.filter(p => p.actual != null && p.pred != null);
  const mae = done.length ? done.reduce((a, p) => a + Math.abs(p.pred - p.actual), 0) / done.length : null;
  const inside = done.filter(p => p.lo != null && p.hi != null);
  const cover = inside.length ? inside.filter(p => p.actual >= p.lo && p.actual <= p.hi).length / inside.length : null;
  const dist = new Map();
  if (s && s.frame) for (const a of s.frame(T)) dist.set(a.i, a);
  const home = App.home || App.meta.airport;
  const distOf = p => {
    const a = p.i ? dist.get(p.i) : [...dist.values()].find(x => x.c === p.c);
    return a && a.ph !== PH.GROUND ? distNm(a.lat, a.lon, home.lat, home.lon) : null;
  };
  const mode = App.replay ? 'Replay' : App.liveKind === 'api' ? (App.liveSource?.direct ? 'Live, forecast in your browser' : 'Live from the server')
    : App.liveKind === 'sim' ? 'Simulated live (a recorded day)' : 'No feed';
  // turnaround: forecast next take-off against the actual one, for aircraft that took off again
  const turned = preds.filter(p => p.dep != null && p.dep_act != null);
  const turnMae = turned.length ? turned.reduce((a, p) => a + Math.abs(p.dep - p.dep_act), 0) / turned.length / 60 : null;
  const warm = App.liveSource?.direct && preds.some(p => p.warm);
  const noModel = App.liveSource?.direct && App.forecaster === null;
  const rows = preds.slice(0, 60).map(p => {
    const d = p.actual == null ? distOf(p) : null;
    const err = p.actual != null && p.pred != null ? p.pred - p.actual : null;
    const inRange = p.actual != null && p.lo != null && p.hi != null ? p.actual >= p.lo && p.actual <= p.hi : null;
    return `<li class="arr${p.actual != null ? ' landed' : ''}"><button class="row" data-act="sel" data-c="${esc(p.c)}" data-i="${esc(p.i || '')}">
      <span class="who"><b>${esc(p.c)}</b><span class="chip">${esc(p.a || airlineOf(p.c) || '')}</span><small>${esc(p.t || '')}${p.t && typeName(p.t) ? ` · ${esc(typeName(p.t))}` : ''}</small></span>
      <span class="when"><small>at 100 NM</small> ${hm(p.ts)}${d != null ? `<br><small>${nf(d)} NM out now</small>` : p.land ? `<br><small>landed ${hm(p.land)}</small>` : ''}</span>
      <span class="fc"><b>${signed(p.pred)}</b> min${p.lo != null && p.hi != null ? `<br><small>likely ${signed(p.lo)} to ${signed(p.hi)}</small>` : ''}</span>
      <span class="hc">${p.prob != null ? `<b>${holdChance(p.prob)}</b><br><small>chance of holding${p.fuel != null && p.fuel >= 10 ? `, ~${nf(p.fuel)} kg fuel` : ''}</small>` : ''}</span>
      <span class="act">${p.actual != null ? `actual <b>${signed(p.actual)}</b><br><small>${err != null ? `off by ${nf(Math.abs(err), 1)} min` : ''}${inRange === false ? ', outside the range' : inRange ? ', inside the range' : ''}</small>` : p.div ? `diverted to <b>${esc(p.div)}</b>${p.held_min ? `<br><small>after ${nf(p.held_min)} min holding</small>` : ''}` : '<small>not landed yet</small>'}</span>
      ${nextDeparture(p, home)}
      ${p.why && p.why.length ? `<span class="why">${p.why.map(esc).join(' · ')}</span>` : ''}</button></li>`;
  }).join('');
  put(el, `<div class="wrap">
    <p class="eyebrow">Arrivals · ${esc(home.iata || home.icao)}</p>
    <h1>Every arrival, forecast at 100 NM</h1>
    <p class="lede">When an aircraft crosses 100 NM inbound, the model forecasts the extra minutes it will need to reach the runway beyond an unimpeded approach, with a likely range, the chance it holds and the three inputs that moved the forecast most. It also forecasts when the same aircraft will take off from ${esc(home.iata || home.icao)} again. When it lands, the actual extra time appears next to the forecast, and when it takes off again, the actual departure time.</p>
    <div class="grid g4">
      <div class="tile"><div class="label">Feed</div><div class="fig sm">${esc(mode)}</div><div class="sub">${App.liveKind === 'none' && !App.replay ? 'press Connect live for real flights' : `${nf(preds.length)} forecast${preds.length === 1 ? '' : 's'} so far`}</div></div>
      <div class="tile"><div class="label">Mean absolute error</div><div class="fig">${mae == null ? '–' : nf(mae, 2)}<small>min</small></div><div class="sub">${done.length ? `${nf(done.length)} landed arrival${done.length === 1 ? '' : 's'}` : 'waiting for the first landing'}${turnMae != null ? `; next take-off off by ${nf(turnMae, 0)} min on average (${nf(turned.length)})` : ''}</div></div>
      <div class="tile"><div class="label">Actual inside the range</div><div class="fig">${cover == null ? '–' : nf(cover * 100)}<small>%</small></div><div class="sub">aim about 80%</div></div>
      <div class="tile"><div class="label">Weather</div><div class="fig sm">${App.liveSource?.direct ? (App.metar?.length ? esc(App.metar[App.metar.length - 1].raw.split(' ').slice(1, 4).join(' ')) : 'not available') : 'from the feed'}</div><div class="sub">${App.liveSource?.direct ? 'latest Chennai METAR' : ''}</div></div>
    </div>
    ${noModel ? '<div class="banner">This build has no exported model (<code>hp export-model</code>), so live flights get no forecast.</div>' : ''}
    ${warm ? '<div class="banner">Forecasts made in the first hour of a session use incomplete counts (landings and take-offs in the last hour, recent delays), so they are less accurate.</div>' : ''}
    <section class="card" style="margin-top:14px">${preds.length ? `<ul class="list arrivals">${rows}</ul>` : `<p class="empty">${App.liveKind === 'none' && !App.replay ? 'No live feed. Press Connect live to forecast the flights flying now, or open a replay.' : 'No arrival has crossed 100 NM yet. Keep the page open.'}</p>`}</section>
    <p class="note" style="margin-top:12px">Extra minutes are measured as EUROCONTROL does for the arrival sequencing area: time from 100 NM to touchdown minus the unimpeded time for the same entry direction, runway and aircraft size. In the browser, landings are detected from live positions every few seconds, so the actual time can differ by a few seconds from the recorded analysis.</p>
  </div>`);
}

/** "Next departure from MAA: likely 23:40", then, once it took off, the actual time against the forecast. */
function nextDeparture(p, home) {
  if (p.dep == null) return '';
  const code = esc(home.iata || home.icao);
  if (p.dep_act != null) {
    const off = Math.round((p.dep_act - p.dep) / 60);
    return `<span class="dep">Took off from ${code} again at <b>${hm(p.dep_act)}</b>, forecast ${hm(p.dep)} (${off === 0 ? 'on time' : `${Math.abs(off)} min ${off > 0 ? 'later' : 'earlier'}`})</span>`;
  }
  if (p.dp != null && p.dp < 0.5) {
    return `<span class="dep">Next departure from ${code}: probably not within 6 hours (${holdChance(p.dp)} chance), likely a longer stay</span>`;
  }
  const stay = p.tm != null ? `, about ${nf(p.tm)} min on the ground` : '';
  return `<span class="dep">Next departure from ${code}: likely <b>${hm(p.dep)}</b>${stay}</span>`;
}

function scatter(rows) {
  const pts = rows.filter(r => r.pred_model != null && r.asma100_add_min != null);
  if (!pts.length) return '<p class="empty">No test predictions saved.</p>';
  const W = 640, H = 360, L = 44, B = 34, lo = -5, hi = 25;
  const x = v => L + ((Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo)) * (W - L - 12);
  const y = v => H - B - ((Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo)) * (H - B - 10);
  const ticks = [-5, 0, 5, 10, 15, 20, 25];
  window.__scatter = pts.map(r => ({ X: x(r.pred_model), Y: y(r.asma100_add_min), r }));
  return `<svg class="chart" id="scatter" viewBox="0 0 ${W} ${H}" role="img" aria-label="Scatter of predicted against actual extra minutes for ${pts.length} test arrivals">
    ${ticks.map(t => `<line class="grid" x1="${L}" x2="${W - 12}" y1="${y(t)}" y2="${y(t)}"/><text class="tick" x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${t}</text><text class="tick" x="${x(t)}" y="${H - B + 16}" text-anchor="middle">${t}</text>`).join('')}
    <line class="diag" x1="${x(lo)}" y1="${y(lo)}" x2="${x(hi)}" y2="${y(hi)}"/>
    ${window.__scatter.map(p => `<circle class="sc" cx="${p.X.toFixed(1)}" cy="${p.Y.toFixed(1)}" r="2.6"/>`).join('')}
    <text class="tick" x="${(L + W) / 2}" y="${H - 4}" text-anchor="middle">Predicted extra minutes</text>
    <text class="tick" transform="translate(12 ${(H - B) / 2}) rotate(-90)" text-anchor="middle">Actual extra minutes</text>
    <circle id="schl" r="5" fill="none" stroke="var(--ink)" stroke-width="2" visibility="hidden"/>
    <rect class="hit" x="${L}" y="0" width="${W - L}" height="${H - B}"/></svg>`;
}

function bindScatter(el) {
  const svg = $('#scatter', el);
  if (!svg) return;
  const hl = $('#schl', svg), tip = $('#tip');
  const move = e => {
    const r = svg.getBoundingClientRect(), k = svg.viewBox.baseVal.width / r.width;
    const X = (e.clientX - r.left) * k, Y = (e.clientY - r.top) * k;
    let best = null, bd = (14 * k) ** 2;
    for (const p of window.__scatter) { const d = (p.X - X) ** 2 + (p.Y - Y) ** 2; if (d < bd) { bd = d; best = p; } }
    if (!best) { tip.hidden = true; hl.setAttribute('visibility', 'hidden'); return; }
    hl.setAttribute('cx', best.X); hl.setAttribute('cy', best.Y); hl.setAttribute('visibility', 'visible');
    showTip(`${best.r.callsign}`, `predicted ${signed(best.r.pred_model)} · actual ${signed(best.r.asma100_add_min)} min · ${dayLabel(best.r.asma100_entry_ts)} ${hm(best.r.asma100_entry_ts)}`, e.clientX, e.clientY);
  };
  svg.addEventListener('pointermove', move);
  svg.addEventListener('pointerleave', () => { tip.hidden = true; hl.setAttribute('visibility', 'hidden'); });
}

function renderScoreboard() {
  const el = $('#scoreboard');
  if (!el) return;
  const s = App.liveKind === 'api' ? App.liveState : App.liveKind === 'sim' ? App.sim.tl : null;
  if (!s) { el.innerHTML = '<p class="empty">No live feed.</p>'; return; }
  const done = s.predsAt(nowT()).filter(p => p.actual != null && p.pred != null);
  if (!done.length) { el.innerHTML = '<p class="empty">No predicted arrival has landed yet in this session. Keep the page open.</p>'; return; }
  const mae = done.reduce((a, p) => a + Math.abs(p.pred - p.actual), 0) / done.length;
  el.innerHTML = `<p class="note" style="margin-bottom:6px">Mean absolute error so far: <b>${nf(mae, 2)} min</b> over ${done.length} arrival${done.length === 1 ? '' : 's'}.</p>${predRows(done)}`;
}

// ------------------------------------------------------------------ about page
function renderAbout() {
  const site = App.site || {};
  let mode;
  if (App.liveSource?.direct) mode = `Live mode is on: every 5 seconds this page asks the site's <code>/api/live</code> function for the aircraft around Chennai (from ${esc(App.liveSource.name || 'a free ADS-B API')}) and runs the detectors in your browser. It stays on only while you are connected; otherwise the site is fully static.`;
  else if (App.liveKind === 'api' && App.liveSource?.kind === 'live') mode = `The Live tab follows real-time ADS-B data from a HoldingPattern server, refreshed every couple of seconds${App.transport === 'poll' ? ' (by polling, because this network buffers event streams)' : ''}.${App.api ? '' : ' Replays, insights and the model are static files.'}`;
  else if (App.liveKind === 'api' && App.liveSource?.kind === 'replay') mode = `The server replays ${esc((App.liveSource.days || []).join(', '))} in step with the clock. Start it with <code>--live adsblol</code> for real-time data.`;
  else if (App.liveKind === 'sim') mode = `${App.liveNote === 'unreachable' ? 'The live server is not answering right now, so the' : 'This is the static build. The'} Live tab replays ${esc(dateLabel(site.demo_day))} in step with the clock in Chennai, through the same detectors and model as the live server, and every replay comes from the recorded archive (${esc(periodLabel())}).${App.liveNote ? '' : ' Run the server (<code>hp serve --live adsblol</code>) for real-time data.'}`;
  else mode = 'No live feed is configured; replays, insights and the model are available.';
  $('#about-mode').innerHTML = mode;
  $('#about-attr').textContent = `${App.meta?.attribution || ''} Airports, runways and navaids: OurAirports (public domain). Coastlines: Natural Earth (public domain).`;
  const st = App.store;
  const n = Object.keys(st.data.airports).length;
  $('#about-store').innerHTML = n
    ? `The static data covers ${n} airport${n === 1 ? '' : 's'}, last updated ${esc(dayLabel(st.asOf))} ${esc(hm(st.asOf))} ${F.zone} ${st.fromBrowser ? 'by a live session in this browser' : 'in the snapshot published with this site'}. ${st.local ? '<button class="btn" data-act="clear-store">Clear the live data saved in this browser</button>' : ''}`
    : 'No static airport data yet. Connect live to start recording it.';
  const repo = App.meta?.repo_url;
  $('#about-repo').innerHTML = repo ? `Source code: <a href="${esc(repo)}" rel="noopener">${esc(repo.replace(/^https?:\/\//, ''))}</a>` : '';
}

// ------------------------------------------------------------------ chart tooltips (server-rendered SVG)
function showTip(v, l, x, y) {
  const tip = $('#tip');
  tip.replaceChildren();
  const b = document.createElement('strong'); b.textContent = v;
  const s = document.createElement('span'); s.textContent = l;
  tip.append(b, s); tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = `${Math.min(window.innerWidth - w - 8, Math.max(8, x + 14))}px`;
  tip.style.top = `${y - h - 12 < 8 ? y + 16 : y - h - 12}px`;
}
function bindChartTips(root) {
  root.querySelectorAll('.mark').forEach(el => {
    const show = e => {
      let x, y;
      if (e && e.clientX !== undefined) { x = e.clientX; y = e.clientY; } else { const r = el.getBoundingClientRect(); x = r.left + r.width / 2; y = r.top; }
      showTip(el.getAttribute('data-v') || '', el.getAttribute('data-l') || '', x, y);
      const dx = el.getAttribute('data-x'), xh = el.ownerSVGElement?.querySelector('.xhair');
      if (xh && dx) { xh.setAttribute('x1', dx); xh.setAttribute('x2', dx); xh.style.visibility = 'visible'; }
    };
    const hide = () => { $('#tip').hidden = true; const xh = el.ownerSVGElement?.querySelector('.xhair'); if (xh) xh.style.visibility = 'hidden'; };
    el.addEventListener('pointermove', show); el.addEventListener('pointerleave', hide);
    el.addEventListener('focus', () => show()); el.addEventListener('blur', hide);
  });
}

// ------------------------------------------------------------------ main loop
let lastFrameAt = 0, lastPanelAt = 0, lastT = 0;
function loop(ts) {
  requestAnimationFrame(loop);
  if (document.hidden) return;
  const dt = Math.min(0.5, (ts - lastFrameAt) / 1000);
  if (dt < 1 / 32) return;
  lastFrameAt = ts;
  const r = App.replay;
  if (r && r.playing && !seeking) {
    r.T = Math.min(r.tl.end, r.T + dt * r.speed);
    if (r.T >= r.tl.end) { r.playing = false; $('#pp').classList.add('paused'); $('#pp').setAttribute('aria-label', 'Play'); }
  }
  const T = nowT();
  $('#clock').textContent = `${hms(T)} ${F.zone}`;
  if (r) syncPlayer();
  if (App.judge) judgeTick(T);
  if (App.view === 'arrivals') { if (ts - lastPanelAt > 1000) { lastPanelAt = ts; renderArrivals(); } return; }
  if (['insights', 'model', 'about'].includes(App.view)) { if (ts - lastPanelAt > 2000) { lastPanelAt = ts; if (App.view === 'model') renderScoreboard(); } return; }
  const s = source();
  const live = !r && App.liveKind !== 'none';
  if (s && (T !== lastT || live || App.map.selected !== App.selected || App.map.dirty)) {
    const frame = s.frame(T);
    if (r && r.focusIcao && App.selected == null && !r.focusCleared && frame.some(a => a.i === r.focusIcao)) App.selected = r.focusIcao;
    const hl = App.highlight ? [App.highlight] : [];
    App.map.selected = App.selected;
    const trails = s.trails(frame, T, 300);
    if (App.selected && s.trail && trails.has(App.selected)) trails.set(App.selected, s.trail(App.selected, T, 1500));
    App.map.setFrame(frame, trails, hl);
    lastT = T;
    if (ts - lastOverlayAt > 1000) { lastOverlayAt = ts; updateOverlays(s, T, frame); }
    if (ts - lastPanelAt > 450) {
      lastPanelAt = ts;
      renderSel(T, frame, s);
      if (App.view === 'live') renderLivePanel(T, frame, s);
      else if (App.view === 'replays' && r) renderReplayLive(T, frame);
    }
  } else if (!s && ts - lastPanelAt > 1000) {
    lastPanelAt = ts;
    if (App.view === 'live') renderLivePanel(T, [], null);
    if (ts - lastOverlayAt > 1000) { lastOverlayAt = ts; updateOverlays(null, T, []); App.map.setFrame([], new Map(), App.highlight ? [App.highlight] : []); }
  }
  App.map.draw();
}

// ------------------------------------------------------------------ search, layers and the chart dialog
function currentFrame() { const s = source(); return s ? s.frame(nowT()) : []; }

function bindExplorer() {
  const q = $('#q'), box = $('#qres');
  let results = [], cur = -1;
  const close = () => { box.hidden = true; q.setAttribute('aria-expanded', 'false'); q.removeAttribute('aria-activedescendant'); };
  const mark = () => {
    box.querySelectorAll('[role=option]').forEach((li, k) => li.setAttribute('aria-selected', String(k === cur)));
    if (cur >= 0) { q.setAttribute('aria-activedescendant', `qr-${cur}`); box.querySelector(`#qr-${cur}`)?.scrollIntoView({ block: 'nearest' }); }
  };
  const run = () => {
    const v = q.value.trim();
    if (!v) { close(); return; }
    results = X.search(v, currentFrame());
    box.innerHTML = X.resultsHTML(results);
    box.hidden = false; q.setAttribute('aria-expanded', 'true'); cur = -1;
  };
  const choose = r => {
    if (!r) return;
    close(); q.value = ''; q.blur();
    if (App.replay && r.kind !== 'flight') closeReplay(false);
    if (r.kind !== 'flight' && App.view !== 'live') setView('live');
    if (r.kind === 'airport') focusAirport(r.a);
    else if (r.kind === 'flight') {
      App.selected = r.f.i; App.highlight = null;
      if (r.f.ap && r.f.ap !== App.focus.icao) focusAirport(aptFrom(r.f.ap), { fly: false });
      App.map.flyTo(r.f.lat, r.f.lon, 30);
    } else if (r.kind === 'airline' || r.kind === 'type') {
      setFilter({ kind: r.kind, code: r.code });
      if (App.map.view.s > 0.2) App.map.fitIndia();
    } else if (r.kind === 'hold') showRecordedHold(r.x.apt, r.x.c, r.x.s);
    else if (r.kind === 'navaid') {
      App.map.layers.navaids = true; syncLayerBoxes();
      App.map.flyTo(r.n.lat, r.n.lon, 25);
    }
  };
  q.addEventListener('input', run);
  q.addEventListener('focus', () => { if (q.value.trim()) run(); });
  q.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); if (box.hidden) run(); cur = Math.min(results.length - 1, cur + 1); mark(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); cur = Math.max(-1, cur - 1); mark(); }
    else if (e.key === 'Enter') { e.preventDefault(); choose(results[cur >= 0 ? cur : 0]); }
    else if (e.key === 'Escape') { close(); q.blur(); }
  });
  box.addEventListener('pointerdown', e => { const li = e.target.closest('[data-k]'); if (li) { e.preventDefault(); choose(results[+li.dataset.k]); } });
  q.addEventListener('blur', () => setTimeout(close, 150));
  document.addEventListener('pointerdown', e => { if (!box.hidden && !e.target.closest('.search')) close(); });

  // layers
  try { Object.assign(App.map.layers, JSON.parse(localStorage.getItem('hp.layers') || '{}')); } catch (e) { /* ignore */ }
  const lb = $('#layerbox');
  $('#layers').addEventListener('click', () => { lb.hidden = !lb.hidden; $('#layers').setAttribute('aria-expanded', String(!lb.hidden)); });
  lb.addEventListener('change', e => {
    const k = e.target.dataset.layer;
    if (!k) return;
    App.map.layers[k] = e.target.checked; App.map.dirty = true;
    try { localStorage.setItem('hp.layers', JSON.stringify(App.map.layers)); } catch (e2) { /* ignore */ }
  });
  document.addEventListener('pointerdown', e => { if (!lb.hidden && !e.target.closest('#layerbox, #layers')) { lb.hidden = true; $('#layers').setAttribute('aria-expanded', 'false'); } });
  syncLayerBoxes();

  // chart dialog
  const dlg = $('#chart');
  dlg.addEventListener('click', e => {
    if (e.target === dlg) { closeChart(); return; }
    const b = e.target.closest('[data-act]');
    if (!b) return;
    if (b.dataset.act === 'chart-close') closeChart();
    else if (b.dataset.act === 'chart') openChart(b.dataset.tab);
  });
}

function syncLayerBoxes() {
  document.querySelectorAll('#layerbox input[data-layer]').forEach(i => { i.checked = !!App.map.layers[i.dataset.layer]; });
  App.map.dirty = true;
}

// ------------------------------------------------------------------ boot
async function boot() {
  try { App.site = await getJSON('data/site.json'); } catch (e) { App.site = { mode: 'static' }; }
  App.api = App.site.mode === 'api';
  try {
    App.meta = await getJSON(paths.meta());
  } catch (e) {
    $('#panel-live').innerHTML = '<p class="empty">Could not load the site data.</p>';
    return;
  }
  initFormats(App.meta.airport.timezone);
  const apt = App.meta.airport;
  App.home = { ...apt, icao: apt.icao || apt.iata, runways: App.meta.runways, size: 'L' };
  App.focus = App.home;
  App.map = new MapView($('#map'), { lat: apt.lat, lon: apt.lon, runways: App.meta.runways, rings: App.meta.rings_nm, iata: apt.iata });
  App.map.focus.icao = App.home.icao;
  App.map.onSelect = icao => { App.selected = icao; App.highlight = null; if (App.replay) App.replay.focusCleared = true; };
  App.map.onAirport = a => { if (App.view !== 'live' && !App.replay) setView('live'); focusAirport(App.aptByIcao.get(a.icao) || a, { fly: false }); };
  App.map.onHold = hd => { App.selected = hd.i || null; if (hd.apt && hd.apt !== App.focus.icao) focusAirport(aptFrom(hd.apt), { fly: false }); };
  getJSON('data/basemap.json').then(bm => App.map.setBasemap(bm)).catch(() => {});
  // reference layers and the static store (small files; the site still works without them)
  const opt = path => getJSON(path).catch(() => null);
  const [world, apts, navs, snap] = await Promise.all([opt('data/world.json'), opt('data/india/airports.json'), opt('data/india/navaids.json'), opt('data/india/snapshot.json')]);
  if (world) App.map.setWorld(world);
  if (apts?.airports?.length) {
    App.airports = apts.airports.map(a => (a.icao === App.home.icao ? Object.assign(App.home, { ...a, ...App.home, runways: App.meta.runways }) : a));
    if (!App.airports.includes(App.home)) App.airports.push(App.home);
    App.aptByIcao = new Map(App.airports.map(a => [a.icao, a]));
    App.map.setAirports(App.airports);
  }
  if (navs?.navaids) { App.navaids = navs.navaids; App.map.setNavaids(App.navaids); }
  App.store.load(snap);
  App.store.on(() => { lastOverlayAt = 0; });
  try { const sc = localStorage.getItem('hp.scope'); if (sc === 'india' || sc === 'airport') App.scope = sc; } catch (e) { /* ignore */ }
  X = createExplorer(App, { esc, nf, hm, hms: t => hms(t), dayLabel, zone: () => F.zone, sectionHead, source, nowT });

  await startLive();
  setPill();
  bindExplorer();

  // controls
  document.querySelectorAll('button[data-view]').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));
  $('#panel').addEventListener('click', onPanelClick);
  $('#page-insights').addEventListener('click', onPanelClick);
  $('#page-about').addEventListener('click', onPanelClick);
  // a row on the arrivals board shows that aircraft on the map
  $('#page-arrivals').addEventListener('click', e => {
    const b = e.target.closest('[data-act="sel"]');
    if (!b) return;
    setView(App.replay ? 'replays' : 'live');
    App.selected = selectByCallsign(b.dataset.c, b.dataset.i);
  });
  $('#zin').addEventListener('click', () => App.map.zoomBy(1.6));
  $('#zout').addEventListener('click', () => App.map.zoomBy(1 / 1.6));
  $('#zfit').addEventListener('click', () => App.map.fit());
  $('#zindia').addEventListener('click', () => App.map.fitIndia());
  $('#zworld').addEventListener('click', () => App.map.fitWorld());
  $('#zfull').addEventListener('click', () => {
    const on = !$('#main').classList.contains('mapfull');
    $('#main').classList.toggle('mapfull', on);
    $('#zfull').setAttribute('aria-pressed', String(on));
    setTimeout(() => { App.map.resize(); App.map.dirty = true; }, 0);
  });
  $('#pp').addEventListener('click', () => {
    const r = App.replay; if (!r) return;
    if (r.T >= r.tl.end) r.T = r.tl.start;
    r.playing = !r.playing;
    $('#pp').classList.toggle('paused', !r.playing); $('#pp').setAttribute('aria-label', r.playing ? 'Pause' : 'Play');
  });
  $('#speed').addEventListener('change', e => { if (App.replay) App.replay.speed = +e.target.value; });
  const seek = $('#seek');
  seek.addEventListener('input', () => { const r = App.replay; if (!r) return; seeking = true; r.T = r.tl.start + (+seek.value / 1000) * (r.tl.end - r.tl.start); });
  seek.addEventListener('change', () => { seeking = false; });
  seek.addEventListener('pointerup', () => { seeking = false; });
  $('#pexit').addEventListener('click', () => closeReplay(true));
  $('#connect').addEventListener('click', () => (App.direct ? disconnectDirect() : connectDirect()));
  setConnectBtn('idle');
  $('#judge').hidden = !App.meta.judge;
  $('#judge').addEventListener('click', startJudge);
  $('#judge-card').addEventListener('click', onJudgeClick);
  document.addEventListener('keydown', e => {
    if (e.target.matches('input, select, textarea')) return;
    if (e.key === ' ' && App.replay) { e.preventDefault(); $('#pp').click(); }
    if (e.key === 'Escape') { App.selected = null; App.highlight = null; }
    if (e.key === '/' && !e.ctrlKey && !e.metaKey) { e.preventDefault(); $('#q').focus(); }
  });
  const theme = () => { App.map.readColors(); };
  new MutationObserver(theme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', theme);
  window.addEventListener('hashchange', route);
  route();
  requestAnimationFrame(loop);
}

boot();
