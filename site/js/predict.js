// Arrival forecasts in the browser, with no server: the JavaScript twin of src/holdingpattern/ml.
//
// It evaluates the trees `hp export-model` writes (data/model-trees.json): the median and p10/p90 models, the hold
// chance and hold minutes, and the LightGBM twin whose SHAP contributions (TreeSHAP, as LightGBM computes them)
// give the reasons. It also has the METAR decoder and the feature definitions of ml/features.py, so a forecast made
// here equals the Python one. scripts/check-model.mjs compares the two on every test arrival.

// ------------------------------------------------------------------ Python-compatible number formatting

/** Like Python's f"{v:.{d}f}": correctly rounded, ties (exactly representable halves) to even. */
export function pyFixed(v, d) {
  const s = v.toFixed(d);
  const a = Math.abs(v);
  const exact = a.toPrecision(21);              // enough digits to tell an exact half from a near one
  const dot = exact.indexOf('.');
  if (dot < 0 || exact.includes('e') || !/^50*$/.test(exact.slice(dot + 1 + d))) return s;
  // an exact tie: toFixed rounds away from zero, Python to the even neighbour
  const lo = Math.floor(a * 10 ** d);
  const k = lo % 2 === 0 ? lo : lo + 1;
  return (v < 0 ? '-' : '') + (k / 10 ** d).toFixed(d);
}
export const pyRound = (v, d) => Number(pyFixed(v, d));
const signedPy = (v, d) => (v >= 0 || Object.is(v, 0) ? '+' : '-') + pyFixed(Math.abs(v), d);
const thousands = s => s.replace(/\B(?=(\d{3})+(?!\d))/g, ',');

const isNum = v => typeof v === 'number' && !Number.isNaN(v);
const missing = v => v == null || Number.isNaN(v);

// ------------------------------------------------------------------ trees

function hgbLeaf(tree, x) {
  const { f, t, m, l, r, v } = tree;
  const cats = tree.c, known = tree.k;
  let i = 0;
  while (f[i] !== -1) {
    const val = x[f[i]];
    let left;
    if (missing(val)) left = m[i] === 1;
    else if (cats && cats[i]) {
      if (cats[i].includes(val)) left = true;
      else if (known[i].includes(val)) left = false;
      else left = m[i] === 1;                       // a category not seen in training counts as missing
    } else left = val <= t[i];
    i = left ? l[i] : r[i];
  }
  return v[i];
}

/** Sum of an exported scikit-learn HistGradientBoosting model (raw score), in the same order as scikit-learn. */
export function hgbRaw(model, x) {
  let s = model.base;
  for (const tree of model.trees) s += hgbLeaf(tree, x);
  return s;
}

const K_ZERO = 1e-35;
// LightGBM's Tree::NumericalDecision / CategoricalDecision; returns the child index
function lgbDecision(tree, i, val) {
  const z = tree.z[i];
  if (tree.c && tree.c[i]) {
    let iv;
    if (missing(val)) { if (z === 2) return tree.r[i]; iv = 0; } else { iv = Math.trunc(val); if (iv < 0) return tree.r[i]; }
    return tree.c[i].includes(iv) ? tree.l[i] : tree.r[i];
  }
  let fv = missing(val) ? NaN : val;
  if (Number.isNaN(fv) && z !== 2) fv = 0;
  if ((z === 1 && Math.abs(fv) <= K_ZERO) || (z === 2 && Number.isNaN(fv))) return tree.m[i] === 1 ? tree.l[i] : tree.r[i];
  return fv <= tree.t[i] ? tree.l[i] : tree.r[i];
}

export function lgbRaw(model, x) {
  let s = model.base;
  for (const tree of model.trees) {
    let i = 0;
    while (tree.f[i] !== -1) i = lgbDecision(tree, i, x[tree.f[i]]);
    s += tree.v[i];
  }
  return s;
}

// TreeSHAP (Lundberg et al. 2018), a line-by-line port of LightGBM's Tree::TreeSHAP and its path helpers.
function extendPath(path, depth, zero, one, feature) {
  path[depth] = { f: feature, z: zero, o: one, w: depth === 0 ? 1 : 0 };
  for (let i = depth - 1; i >= 0; i--) {
    path[i + 1].w += (one * path[i].w * (i + 1)) / (depth + 1);
    path[i].w = (zero * path[i].w * (depth - i)) / (depth + 1);
  }
}

function unwindPath(path, depth, index) {
  const one = path[index].o, zero = path[index].z;
  let next = path[depth].w;
  for (let i = depth - 1; i >= 0; --i) {
    if (one !== 0) {
      const tmp = path[i].w;
      path[i].w = (next * (depth + 1)) / ((i + 1) * one);
      next = tmp - (path[i].w * zero * (depth - i)) / (depth + 1);
    } else {
      path[i].w = (path[i].w * (depth + 1)) / (zero * (depth - i));
    }
  }
  for (let i = index; i < depth; ++i) { path[i].f = path[i + 1].f; path[i].z = path[i + 1].z; path[i].o = path[i + 1].o; }
}

function unwoundPathSum(path, depth, index) {
  const one = path[index].o, zero = path[index].z;
  let next = path[depth].w, total = 0;
  for (let i = depth - 1; i >= 0; --i) {
    if (one !== 0) {
      const tmp = (next * (depth + 1)) / ((i + 1) * one);
      total += tmp;
      next = path[i].w - tmp * zero * ((depth - i) / (depth + 1));
    } else if (zero !== 0) {
      total += path[i].w / zero / ((depth - i) / (depth + 1));
    }
  }
  return total;
}

function treeShap(tree, x, phi, node, depth, parentPath, pZero, pOne, pFeature) {
  const path = parentPath.slice(0, depth).map(e => ({ ...e }));
  extendPath(path, depth, pZero, pOne, pFeature);
  if (tree.f[node] === -1) {
    for (let i = 1; i <= depth; ++i) {
      const w = unwoundPathSum(path, depth, i);
      const el = path[i];
      phi[el.f] += w * (el.o - el.z) * tree.v[node];
    }
    return;
  }
  const hot = lgbDecision(tree, node, x[tree.f[node]]);
  const cold = hot === tree.l[node] ? tree.r[node] : tree.l[node];
  const w = tree.n[node];
  const hotZero = tree.n[hot] / w, coldZero = tree.n[cold] / w;
  let inZero = 1, inOne = 1;
  let k = 0;
  for (; k <= depth; ++k) if (path[k].f === tree.f[node]) break;
  if (k !== depth + 1) {
    inZero = path[k].z; inOne = path[k].o;
    unwindPath(path, depth, k);
    depth -= 1;
  }
  treeShap(tree, x, phi, hot, depth + 1, path, hotZero * inZero, inOne, tree.f[node]);
  treeShap(tree, x, phi, cold, depth + 1, path, coldZero * inZero, 0, tree.f[node]);
}

function expectedValue(tree) {
  const leaves = [];
  for (let i = 0; i < tree.f.length; i++) if (tree.f[i] === -1) leaves.push(i);
  if (leaves.length === 1) return tree.v[leaves[0]];
  const total = tree.n[0];
  let e = 0;
  for (const i of leaves) e += (tree.n[i] / total) * tree.v[i];
  return e;
}

/** SHAP contributions per feature, plus the base value last (as LightGBM's predict(pred_contrib=True)). */
export function lgbContrib(model, x, nFeatures) {
  const phi = new Array(nFeatures + 1).fill(0);
  for (const tree of model.trees) {
    phi[nFeatures] += expectedValue(tree);
    if (tree.f.length > 1) treeShap(tree, x, phi, 0, 0, [], 1, 1, -1);
  }
  return phi;
}

// ------------------------------------------------------------------ reasons (ml/explain.py)

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const SECTOR_NAMES = { N: 'north', NE: 'north-east', E: 'east', SE: 'south-east', S: 'south', SW: 'south-west', W: 'west', NW: 'north-west' };

function pyRoundHalfEven(v) {   // Python's round(v) to an integer
  const f = Math.floor(v), diff = v - f;
  if (diff > 0.5) return f + 1;
  if (diff < 0.5) return f;
  return f % 2 === 0 ? f : f + 1;
}
const nWord = (v, one, many) => { const k = pyRoundHalfEven(v); return `${k} ${k === 1 ? one : many}`; };

function hhmm(s, c) {
  let hour = ((Math.atan2(s, c) / (2 * Math.PI)) * 24) % 24;
  if (hour < 0) hour += 24;
  let h = Math.trunc(hour), m = pyRoundHalfEven((hour % 1) * 60);
  if (m === 60) { h = (h + 1) % 24; m = 0; }
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

export function describe(feature, feats, runways, sectors) {
  const v = feats[feature];
  if (feature === 'time_of_day') {
    const s = feats.hour_sin, c = feats.hour_cos;
    return missing(s) || missing(c) ? 'time of day' : `time of day (${hhmm(s, c)})`;
  }
  if (missing(v)) {
    return { recent_add_min: 'no recent landings to compare with', runway_idx: 'runway in use not known',
      sector_idx: 'entry direction not known' }[feature] || `${feature.replaceAll('_', ' ')} not reported`;
  }
  const S = sectors || ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  switch (feature) {
    case 'inbound_100nm': return `${nWord(v, 'arrival', 'arrivals')} already inbound`;
    case 'airborne_100nm': return `${nWord(v, 'aircraft', 'aircraft')} airborne within 100 NM`;
    case 'airborne_40nm': return `${nWord(v, 'aircraft', 'aircraft')} within 40 NM`;
    case 'holding_now': return v < 0.5 ? 'nobody holding now' : `${nWord(v, 'aircraft', 'aircraft')} holding now`;
    case 'arrivals_60m': return `${nWord(v, 'landing', 'landings')} in the last hour`;
    case 'departures_60m': return `${nWord(v, 'take-off', 'take-offs')} in the last hour`;
    case 'recent_add_min': return `recent arrivals took ${signedPy(v, 1)} min extra`;
    case 'dow': return DAYS[((Math.trunc(v) % 7) + 7) % 7];
    case 'sector_idx': { const k = Math.trunc(v); return k >= 0 && k < S.length ? `arriving from the ${SECTOR_NAMES[S[k]] || S[k]}` : 'entry direction'; }
    case 'wake_heavy': return v >= 0.5 ? 'heavy aircraft' : 'medium or light aircraft';
    case 'runway_idx': { const k = Math.trunc(v); return runways && k >= 0 && k < runways.length ? `runway ${runways[k]} in use` : 'runway in use'; }
    case 'wind_kt': return `wind ${pyFixed(v, 0)} kt`;
    case 'gust_kt': return `gusts ${pyFixed(v, 0)} kt`;
    case 'vis_m': return v >= 9999 ? 'visibility 10 km or more' : `visibility ${pyFixed(v / 1000, 1)} km`;
    case 'ceiling_ft': return `cloud base ${thousands(pyFixed(v, 0))} ft`;
    case 'has_ts': return v >= 0.5 ? 'thunderstorm or towering cloud reported' : 'no thunderstorm';
    case 'has_rain': return v >= 0.5 ? 'rain reported' : 'no rain';
    case 'has_obscuration': return v >= 0.5 ? 'haze or mist' : 'clear air';
    case 'crosswind_kt': return `crosswind ${pyFixed(v, 0)} kt`;
    default: return `${feature.replaceAll('_', ' ')} ${v}`;
  }
}

export function reasonsFrom(contrib, features, feats, top = 3, runways = null, sectors = null) {
  const groups = new Map();
  features.forEach((f, k) => {
    const key = f === 'hour_sin' || f === 'hour_cos' ? 'time_of_day' : f;
    groups.set(key, (groups.get(key) || 0) + contrib[k]);
  });
  // stable sort by |contribution|, largest first (Python's sorted keeps insertion order for ties)
  const order = [...groups.keys()].map((k, idx) => [k, idx]).sort((a, b) => Math.abs(groups.get(b[0])) - Math.abs(groups.get(a[0])) || a[1] - b[1]);
  return order.slice(0, top).map(([k]) => {
    const c = groups.get(k);
    return { feature: k, min: pyRound(c, 2), text: `${describe(k, feats, runways, sectors)}: ${signedPy(c, 1)} min` };
  });
}

// ------------------------------------------------------------------ METAR (enrich/metar.py)

const WIND_RE = /^(?<dir>\d{3}|VRB)(?<spd>\d{2,3})(?:G(?<gst>\d{2,3}))?(?<unit>KT|MPS)$/;
const VIS_RE = /^(?<vis>\d{4})(?:NDV)?$/;
const WX_RE = /^(?<int>[+-]|VC)?(?<desc>MI|PR|BC|DR|BL|SH|TS|FZ)?(?<ph>(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)+)?$/;
const CLOUD_RE = /^(?<cov>FEW|SCT|BKN|OVC|VV)(?<base>\d{3}|\/\/\/)(?<type>CB|TCU|\/\/\/)?$/;
const TEMP_RE = /^(?<t>M?\d{2})\/(?<d>M?\d{2})?$/;
const QNH_RE = /^Q(?<q>\d{4})$/;
const TIME_RE = /^\d{6}Z$/;
const TREND = new Set(['NOSIG', 'BECMG', 'TEMPO', 'RMK']);
const OBSCURATIONS = ['BR', 'FG', 'FU', 'HZ', 'DU', 'SA'];

export function decodeMetar(raw) {
  const out = { raw: raw.trim(), wind_dir: null, wind_kt: null, gust_kt: null, vis_m: null, wx: '', ceiling_ft: null, cb: false };
  const wx = [];
  const tokens = raw.replaceAll('=', ' ').split(/\s+/).filter(Boolean);
  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    if (TREND.has(tok)) break;
    if (i < 2 || ['METAR', 'SPECI', 'COR', 'AUTO'].includes(tok) || TIME_RE.test(tok)) continue;
    if (tok === 'CAVOK') { out.vis_m = 10000; continue; }
    let m;
    if ((m = WIND_RE.exec(tok))) {
      const factor = m.groups.unit === 'MPS' ? 1.94384 : 1.0;
      out.wind_dir = m.groups.dir === 'VRB' ? null : Number(m.groups.dir);
      out.wind_kt = pyRound(Number(m.groups.spd) * factor, 1);
      out.gust_kt = m.groups.gst ? pyRound(Number(m.groups.gst) * factor, 1) : null;
      continue;
    }
    if (out.vis_m == null && (m = VIS_RE.exec(tok))) { out.vis_m = Number(m.groups.vis); continue; }
    if ((m = CLOUD_RE.exec(tok))) {
      if (m.groups.type === 'CB' || m.groups.type === 'TCU') out.cb = true;
      if (['BKN', 'OVC', 'VV'].includes(m.groups.cov) && m.groups.base !== '///') {
        const base = Number(m.groups.base) * 100;
        out.ceiling_ft = out.ceiling_ft == null ? base : Math.min(out.ceiling_ft, base);
      }
      continue;
    }
    if (TEMP_RE.test(tok) || QNH_RE.test(tok)) continue;
    if ((m = WX_RE.exec(tok)) && (m.groups.ph || m.groups.desc)) wx.push(tok);
  }
  out.wx = wx.join(' ');
  out.has_ts = wx.some(w => w.includes('TS')) || out.cb;
  out.has_rain = wx.some(w => w.includes('RA') || w.includes('SH'));
  out.has_obscuration = wx.some(w => OBSCURATIONS.some(o => w.includes(o)));
  return out;
}

export function windComponents(dir, kt, rwyHeading) {
  if (missing(dir) || missing(kt) || missing(rwyHeading)) return [null, null];
  const ang = ((dir - rwyHeading) * Math.PI) / 180;
  return [pyRound(kt * Math.cos(ang), 1), pyRound(Math.abs(kt * Math.sin(ang)), 1)];
}

const WX_KEYS = ['wind_kt', 'gust_kt', 'vis_m', 'ceiling_ft', 'has_ts', 'has_rain', 'has_obscuration'];
export function weatherFeatures(metar, rwyHeading) {
  const out = {};
  if (!metar) { for (const k of WX_KEYS) out[k] = NaN; out.crosswind_kt = NaN; return out; }
  for (const k of WX_KEYS) { const v = metar[k]; out[k] = v == null || Number.isNaN(v) ? NaN : Number(v); }
  const [, cross] = windComponents(metar.wind_dir, metar.wind_kt, rwyHeading);
  out.crosswind_kt = cross == null ? NaN : cross;
  return out;
}

// ------------------------------------------------------------------ features (ml/features.py live_features)

const DOW = { Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5, Sun: 6 };
const fmtCache = new Map();
/**
 * Local time of day as sine and cosine, and the weekday (Monday = 0). ``table``: Python's sine and cosine for each
 * minute of the day (model.hour_table). JavaScript's Math.sin and Python's math.sin differ in the last bit for about
 * 1 minute in 25, and a split threshold can sit exactly on such a value, so the browser uses Python's numbers.
 */
export function timeFeatures(ts, tz, table = null) {
  if (!fmtCache.has(tz)) fmtCache.set(tz, new Intl.DateTimeFormat('en-US', { timeZone: tz, hourCycle: 'h23', hour: '2-digit', minute: '2-digit', weekday: 'short' }));
  const p = Object.fromEntries(fmtCache.get(tz).formatToParts(new Date(ts * 1000)).map(x => [x.type, x.value]));
  const h = Number(p.hour) % 24, m = Number(p.minute);
  const row = table && table[h * 60 + m];
  if (row) return { hour_sin: row[0], hour_cos: row[1], dow: DOW[p.weekday] };
  const hour = h + m / 60;
  return { hour_sin: Math.sin((2 * Math.PI * hour) / 24), hour_cos: Math.cos((2 * Math.PI * hour) / 24), dow: DOW[p.weekday] };
}

/**
 * The model's inputs at the moment an arrival crosses 100 NM.
 * @param snap   counts from the live engine: airborne_100nm, airborne_40nm, inbound_100nm, holding_now, arrivals_60m,
 *               departures_60m, recent_add_min (null when unknown), arr_runway
 * @param metar  decoded METAR in force (or null)
 */
export function liveFeatures(model, snap, entryTs, sector, wake, metar) {
  const feats = {};
  for (const k of ['airborne_100nm', 'airborne_40nm', 'inbound_100nm', 'holding_now', 'arrivals_60m', 'departures_60m']) feats[k] = Number(snap[k] || 0);
  feats.recent_add_min = snap.recent_add_min == null ? NaN : Number(snap.recent_add_min);
  Object.assign(feats, timeFeatures(entryTs, model.timezone, model.hour_table));
  const si = model.sectors.indexOf(sector);
  feats.sector_idx = si >= 0 ? si : NaN;
  feats.wake_heavy = wake === 'H' ? 1 : 0;
  const rw = snap.arr_runway, ri = (model.runways || []).indexOf(rw);
  feats.runway_idx = ri >= 0 ? ri : NaN;
  Object.assign(feats, weatherFeatures(metar, model.runwayHeadings?.[rw] ?? null));
  return feats;
}

// ------------------------------------------------------------------ the forecast

export class Forecaster {
  constructor(model) {
    this.m = model;
    this.features = model.features;
    this.heavy = new Set(model.heavy_types || []);
  }

  wake(typecode) { return typecode && this.heavy.has(typecode) ? 'H' : 'M'; }

  vector(feats) { return this.features.map(f => (isNum(feats[f]) ? feats[f] : NaN)); }

  fuelFlow(typecode) {
    const t = this.m.fuel;
    if (!t) return null;
    if (typecode && t.per_type_kg_min[typecode] != null) return t.per_type_kg_min[typecode];
    if (typecode && t.openap_level_kg_min && t.openap_level_kg_min[typecode] != null) {
      return pyRound(t.openap_level_kg_min[typecode] * (t.openap_scale ?? 1), 2);
    }
    return t.default_kg_min ?? null;
  }

  /** Same numbers as ml/models.py predict_frame for one row (x: feature vector in model order). */
  predictVector(x, typecode) {
    const M = this.m.models;
    const p50 = this.m.main === 'lightgbm' && M.explain ? lgbRaw(M.explain, x) : hgbRaw(M.p50, x);
    let p10 = NaN, p90 = NaN;
    if (M.q10 && M.q90) {
      const adj = this.m.range_adjust_min || 0;
      p10 = Math.min(hgbRaw(M.q10, x) - adj, p50);
      p90 = Math.max(hgbRaw(M.q90, x) + adj, p50);
    }
    const holdProb = M.hold ? 1 / (1 + Math.exp(-hgbRaw(M.hold, x))) : NaN;
    const expHold = M.hold && M.hold_min ? holdProb * Math.max(0, hgbRaw(M.hold_min, x)) : NaN;
    const flow = this.fuelFlow(typecode);
    const fuel = flow == null ? NaN : expHold * flow;
    return { p10, p50, p90, hold_prob: holdProb, exp_hold_min: expHold, exp_fuel_kg: fuel, exp_co2_kg: fuel * (this.m.co2_per_kg_fuel || 3.16) };
  }

  reasons(x, feats, top = 3) {
    const M = this.m.models;
    if (!M.explain) return [];
    const contrib = lgbContrib(M.explain, x, this.features.length);
    return reasonsFrom(contrib, this.features, feats, top, this.m.runways, this.m.sectors);
  }

  /** The forecast for one arrival: {p10, p50, p90, hold_prob, exp_hold_min, exp_fuel_kg, exp_co2_kg, reasons}. */
  predict(feats, typecode) {
    const x = this.vector(feats);
    const out = this.predictVector(x, typecode);
    const named = Object.fromEntries(this.features.map((f, k) => [f, x[k]]));
    out.reasons = this.reasons(x, named);
    return out;
  }

  /**
   * When the aircraft takes off from here again (ml/predict.py predict_turnaround): expected landing = 100 NM time +
   * unimpeded time + forecast extra minutes; next take-off = expected landing + forecast minutes on the ground.
   * Returns {eta_ts, turn_min, depart_prob, next_takeoff_ts}, or null without a turnaround model or unimpeded time.
   */
  turnaround(predAddMin, entryTs, unimpededS, callsign, typecode, wakeHeavy) {
    const T = this.m.turnaround;
    if (!T || unimpededS == null || !isNum(predAddMin)) return null;
    const eta = entryTs + unimpededS + predAddMin * 60;
    const x = turnFeatures(T, predAddMin, eta, callsign, typecode, wakeHeavy, this.m.timezone, this.m.hour_table);
    const turn = hgbRaw(T.turn, x);
    const prob = T.depart ? 1 / (1 + Math.exp(-hgbRaw(T.depart, x))) : NaN;
    return { eta_ts: eta, turn_min: turn, depart_prob: prob, next_takeoff_ts: eta + turn * 60 };
  }
}

// ------------------------------------------------------------------ turnaround inputs (ml/turnaround.py)

/** ICAO airline designator: the first three letters of the callsign. */
export function airlineCode(callsign) {
  if (typeof callsign !== 'string' || callsign.length < 4 || !/^[A-Za-z]{3}$/.test(callsign.slice(0, 3))) return null;
  return callsign.slice(0, 3).toUpperCase();
}

/** Feature vector of one turnaround forecast, in the model's order (turn_features in Python). */
export function turnFeatures(T, predAddMin, etaTs, callsign, typecode, wakeHeavy, tz, hourTable = null) {
  let eta = { eta_hour_sin: NaN, eta_hour_cos: NaN, eta_dow: NaN };
  if (Number.isFinite(etaTs)) {
    const t = timeFeatures(etaTs, tz, hourTable);
    eta = { eta_hour_sin: t.hour_sin, eta_hour_cos: t.hour_cos, eta_dow: t.dow };
  }
  const al = T.vocab.airlines.indexOf(airlineCode(callsign));
  const ty = typeof typecode === 'string' ? T.vocab.types.indexOf(typecode) : -1;
  const named = { pred_add_min: predAddMin, ...eta, airline_idx: al >= 0 ? al : NaN, type_idx: ty >= 0 ? ty : NaN, wake_heavy: wakeHeavy };
  return T.features.map(f => (isNum(named[f]) ? named[f] : NaN));
}

// ------------------------------------------------------------------ additional ASMA time (processing/kpi.py)

const LEVELS = [['sector', 'runway', 'wake'], ['sector', 'runway'], ['sector'], []];
export function unimpededFor(ref, sector, runway, wake) {
  if (!ref) return null;
  const values = { sector, runway, wake };
  for (const keys of LEVELS) {
    const name = keys.join('|') || 'all';
    if (keys.length && keys.some(k => values[k] == null)) continue;
    const key = keys.length ? keys.map(k => String(values[k])).join('|') : 'all';
    const v = ref.levels?.[name]?.[key];
    if (v != null) return v;
  }
  return null;
}
