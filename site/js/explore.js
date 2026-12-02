// India explorer: search, the airport panel (live or static), and the approach chart / navaids / routes dialog.
// Everything here renders from three inputs: the reference data (airports, runways, navaids from OurAirports),
// the live session (when connected) and the static store (store.js) when not.

import { PH, distNm, bearing } from './timeline.js';
import { offset, approaches } from './map.js';
import { AIRLINES, airlineOf, flightNo, typeName, typeShort } from './ref.js';

const COMPASS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
const SECTOR_ORDER = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
const FT_PER_NM_3DEG = 6076.12 * Math.tan(3 * Math.PI / 180);   // about 318 ft per NM on a 3° glide path
const AIP_URL = 'https://aim-india.aai.aero/';

export function createExplorer(App, h) {
  const { esc, nf, hm, dayLabel } = h;

  // ---------------------------------------------------------------- small helpers
  const aptName = a => a ? `${a.iata || a.icao}` : '';
  const ago = ts => {
    if (!ts) return 'never';
    const s = Date.now() / 1000 - ts;
    if (s < 90) return 'just now';
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`;
    return `${dayLabel(ts)}`;
  };
  const altText = alt => alt == null ? '–' : alt >= 10000 ? `FL${String(Math.round(alt / 100)).padStart(3, '0')}` : `${nf(Math.round(alt / 100) * 100)} ft`;
  const dirFrom = (apt, lat, lon) => `${nf(distNm(apt.lat, apt.lon, lat, lon))} NM ${COMPASS[Math.round(bearing(apt.lat, apt.lon, lat, lon) / 45) % 8]}`;
  const airlineLabel = c => airlineOf(c) || (c ? c.slice(0, 3) : '');
  function flightCell(c, t) {
    const fn = flightNo(c);
    return `<div class="t1">${esc(c || '?')}${fn ? ` <span class="note">${esc(fn)}</span>` : ''}</div>
      <div class="t2">${[airlineLabel(c), typeName(t)].filter(Boolean).map(esc).join(' · ') || 'Unknown operator'}</div>`;
  }

  // ---------------------------------------------------------------- live or static, per airport
  /** Does the current live source cover this airport? */
  function liveCovers(apt) {
    if (!apt) return false;
    if (App.replay) return false;
    if (App.liveKind === 'api' && App.liveSource?.direct) return !!App.direct?.multi || distNm(apt.lat, apt.lon, App.focus.lat, App.focus.lon) < 100;
    if (App.liveKind === 'api' || App.liveKind === 'sim') return apt.icao === App.home.icao;
    return false;
  }

  /** Aircraft in the current frame attributed to an airport. */
  function aircraftFor(apt, frame) {
    return frame.filter(a => {
      if (a.ph === PH.GROUND) return false;
      if (a.ap != null) return a.ap === apt.icao;
      return distNm(apt.lat, apt.lon, a.lat, a.lon) <= 100;
    }).map(a => ({ ...a, dist: distNm(apt.lat, apt.lon, a.lat, a.lon), brg: bearing(apt.lat, apt.lon, a.lat, a.lon) }));
  }

  function mixOf(list, key) {
    const m = {};
    for (const a of list) { const k = key(a); if (k) m[k] = (m[k] || 0) + 1; }
    return m;
  }

  // ---------------------------------------------------------------- panel sections
  function header(apt, live) {
    const info = App.store.airport(apt.icao);
    const badge = live
      ? `<span class="chip live">${App.liveKind === 'sim' ? 'Simulated live' : 'Live'}</span>`
      : `<span class="chip">Static${info?.seen ? ` · ${esc(ago(info.seen))}` : ''}</span>`;
    const rws = (apt.runways || []).map(r => r.name).join(', ');
    return `<section class="card apt-card">
      <div class="apt-h"><div><p class="eyebrow">${esc(apt.icao)}${apt.iata ? ` · ${esc(apt.iata)}` : ''}</p>
        <h2>${esc(apt.name)}</h2></div>${badge}</div>
      <p class="note">${[apt.city, apt.region, apt.elevation_ft != null ? `${nf(apt.elevation_ft)} ft` : null, rws ? `Runways ${rws}` : null].filter(Boolean).map(esc).join(' · ')}</p>
      <div class="apt-actions">
        <button class="btn primary" data-act="chart" data-tab="approach">Approach chart</button>
        <button class="btn" data-act="chart" data-tab="navaids">Navaids &amp; waypoints</button>
        <button class="btn" data-act="chart" data-tab="routes">Routes</button>
        <button class="btn" data-act="fit-apt" aria-label="Zoom to ${esc(apt.name)}">Zoom to</button>
      </div></section>`;
  }

  function staticNote(apt) {
    const info = App.store.airport(apt.icao);
    const canLive = !!App.site?.live_api && !App.api;
    const src = App.store.fromBrowser ? 'from your last live session in this browser' : 'from the snapshot published with this site';
    const btn = canLive && !App.direct ? ' <button class="btn primary" data-act="connect">Connect live</button>' : '';
    if (!info) return `<div class="banner"><b>No live data for ${esc(aptName(apt))} yet.</b> Nothing has been recorded here. Connect live to start recording; what you see is saved and shown here next time.${btn}</div>`;
    return `<div class="banner"><b>Static data.</b> The last picture of ${esc(aptName(apt))}, recorded ${esc(ago(info.seen))} ${src}. It updates by itself whenever a live session receives newer data.${btn}</div>`;
  }

  function kpis(k) {
    return `<div class="kpis">
      <div class="kpi"><div class="v">${nf(k.air)}</div><div class="l">Airborne within 100 NM</div></div>
      <div class="kpi hold"><div class="v">${nf(k.holding)}</div><div class="l">Holding</div></div>
      <div class="kpi"><div class="v">${k.rw ? esc(k.rw) : '–'}</div><div class="l">Arrival runway</div></div>
      <div class="kpi"><div class="v">${nf(k.arr)}</div><div class="l">Inbound</div></div>
      <div class="kpi"><div class="v">${nf(k.dep)}</div><div class="l">Departing</div></div>
      <div class="kpi"><div class="v">${nf(k.types)}</div><div class="l">Aircraft types</div></div>
    </div>`;
  }

  function trafficRows(list, empty, kind) {
    if (!list.length) return `<p class="empty">${empty}</p>`;
    return `<ul class="list">${list.slice(0, 12).map(a => {
      const eta = kind === 'arr' && a.gs > 60 ? Math.round((a.dist / a.gs) * 60) : null;
      return `<li><button class="row" data-act="sel" data-i="${esc(a.i || '')}" data-c="${esc(a.c || '')}">
        <span class="ic ${kind}"><svg viewBox="0 0 24 24">${kind === 'arr' ? '<path d="M3 17h18M5 13l14-3M15 6l4 4"/>' : '<path d="M3 19h18M5 15l13-7M14 5l5 2"/>'}</svg></span>
        <span class="main">${flightCell(a.c, a.t)}</span>
        <span class="side"><b>${nf(a.dist)}</b> NM ${a.brg != null ? COMPASS[Math.round(a.brg / 45) % 8] : ''}<br>${altText(a.alt)}${eta != null ? ` · ~${eta} min` : ''}</span></button></li>`;
    }).join('')}</ul>`;
  }

  function bars(mix, label, n = 6) {
    const rows = Object.entries(mix).sort((a, b) => b[1] - a[1]).slice(0, n);
    if (!rows.length) return '';
    const max = rows[0][1];
    return `<div class="mix"><h3>${label}</h3><ul class="imp">${rows.map(([k, v]) => `<li><button class="linkish" data-act="filter" data-kind="${label === 'Airlines' ? 'airline' : 'type'}" data-code="${esc(k)}">${esc(label === 'Airlines' ? (AIRLINES[k]?.[0] || k) : typeShort(k))}</button><span class="v">${nf(v)}</span><div class="bar"><i style="width:${(v / max) * 100}%"></i></div></li>`).join('')}</ul></div>`;
  }

  function holdList(holds, apt, live) {
    if (!holds.length) return `<p class="empty">${live ? 'No aircraft holding.' : 'No holds recorded here.'}</p>`;
    return `<ul class="list">${holds.slice(0, 12).map(x => `<li><button class="row" data-act="${live ? 'sel' : 'hold'}" data-i="${esc(x.i || '')}" data-c="${esc(x.c || '')}" data-apt="${esc(x.apt || apt?.icao || '')}" data-s="${x.s}">
      <span class="ic hold"><svg viewBox="0 0 24 24"><rect x="3" y="8" width="18" height="8" rx="4"/></svg></span>
      <span class="main">${flightCell(x.c, x.t)}<div class="t2">${live ? `since ${hm(x.s)}` : `${dayLabel(x.s)} ${hm(x.s)}`}${x.alt ? ` · ${altText(x.alt)}` : ''}${x.lat != null && apt ? ` · ${dirFrom(apt, x.lat, x.lon)}` : ''}${!apt && x.apt ? ` · near ${esc(aptLabel(x.apt))}` : ''}</div></span>
      <span class="side"><b>${nf(live ? Math.max(0, (Date.now() / 1000 - x.s) / 60) : x.min, live ? 0 : 1)}</b> min${x.laps ? `<br>${x.laps} lap${x.laps === 1 ? '' : 's'}` : ''}</span></button></li>`).join('')}</ul>`;
  }

  const aptLabel = icao => { const a = App.aptByIcao.get(icao); return a ? (a.iata || a.icao) : icao; };

  function reference(apt) {
    const navs = navaidsNear(apt, 40).slice(0, 8);
    const apps = approaches(apt.runways);
    return `<details class="card ref"><summary><h2>Runways &amp; approaches</h2><small>${apps.length} runway ends</small></summary>
        ${apps.length ? `<ul class="list compact">${apps.map(p => `<li class="kv"><b>RWY ${esc(p.ident)}</b><span>final course ${String(Math.round(p.hdg)).padStart(3, '0')}°T · 3° path: ${nf(Math.round((apt.elevation_ft + 3 * FT_PER_NM_3DEG) / 10) * 10)} ft at 3 NM, ${nf(Math.round((apt.elevation_ft + 5 * FT_PER_NM_3DEG) / 10) * 10)} ft at 5 NM</span></li>`).join('')}</ul>` : '<p class="empty">No runway data.</p>'}
        <button class="btn" data-act="chart" data-tab="approach">Open the approach chart</button></details>
      <details class="card ref"><summary><h2>Navaids nearby</h2><small>within 40 NM</small></summary>
        ${navs.length ? `<ul class="list compact">${navs.map(n => `<li class="kv"><b>${esc(n.id)}</b><span>${esc(n.type)} ${esc(n.name)}${n.freq ? ` · ${esc(n.freq)}` : ''} · ${dirFrom(apt, n.lat, n.lon)}</span></li>`).join('')}</ul>` : '<p class="empty">No navaids in the open data within 40 NM.</p>'}
      </details>`;
  }

  function navaidsNear(apt, nm) {
    return App.navaids.map(n => ({ ...n, d: distNm(apt.lat, apt.lon, n.lat, n.lon) })).filter(n => n.d <= nm).sort((a, b) => a.d - b.d);
  }

  /** The airport part of the Live panel. Returns HTML. */
  function airportPanel(apt, T, frame, s, opts = {}) {
    const live = liveCovers(apt);
    let out = header(apt, live);
    if (live && s && opts.traffic === false) return out;
    if (live && s) {
      const list = aircraftFor(apt, frame);
      const arr = list.filter(a => a.ph === PH.ARR || a.ph === PH.HOLD).sort((a, b) => a.dist - b.dist);
      const dep = list.filter(a => a.ph === PH.DEP).sort((a, b) => a.dist - b.dist);
      const k = s.kpisAt(T, frame);
      const st = s.airports?.[apt.icao];
      const types = mixOf(list, a => a.t), airlines = mixOf(list, a => a.c && a.c.slice(0, 3));
      out += `${opts.kpis === false ? '' : `<section>${h.sectionHead('Right now', `${h.hms(T)} ${h.zone()}`)}${kpis({ air: list.length, holding: k.holding_now, rw: st?.rw || k.arr_runway, arr: arr.length, dep: dep.length, types: Object.keys(types).length })}</section>`}
        <section class="card">${h.sectionHead('Coming in', 'airline, type, distance, estimate at current speed')}${trafficRows(arr, 'No arrivals inbound right now.', 'arr')}</section>
        <section class="card">${h.sectionHead('Departing')}${trafficRows(dep, 'No departures climbing out right now.', 'dep')}</section>
        <section class="card">${h.sectionHead('Traffic mix', 'airborne within 100 NM')}<div class="mixes">${bars(airlines, 'Airlines')}${bars(types, 'Aircraft types')}</div></section>`;
    } else {
      const info = App.store.airport(apt.icao);
      out += staticNote(apt);
      if (info) {
        const inbound = (info.inbound || []).map(a => ({ ...a }));
        out += `<section>${h.sectionHead('Last recorded', esc(ago(info.seen)))}${kpis({ air: info.air, holding: info.holding, rw: info.rw, arr: info.arr, dep: info.dep, types: Object.keys(info.types || {}).length })}</section>
          <section class="card">${h.sectionHead('Recorded holds', `${(info.holds || []).length} kept`)}${holdList((info.holds || []).map(x => ({ ...x, apt: apt.icao })), apt, false)}</section>
          <section class="card">${h.sectionHead('Was coming in', esc(ago(info.seen)))}${trafficRows(inbound, 'No arrivals were inbound.', 'arr')}</section>
          <section class="card">${h.sectionHead('Traffic mix', 'as last recorded')}<div class="mixes">${bars(info.airlines || {}, 'Airlines')}${bars(info.types || {}, 'Aircraft types')}</div></section>`;
      }
    }
    return out;
  }

  /** "Holding now across India" (live) or the newest recorded holds (static). */
  function indiaHolds(s) {
    if (App.direct?.multi && s) {
      const holds = s.holdsAt().filter(x => x.apt);
      return `<section class="card">${h.sectionHead('Holding now · all India', `${holds.length}`)}${holdList(holds, null, true)}</section>`;
    }
    const rec = App.store.holds().slice(0, 8);
    if (!rec.length) return '';
    return `<section class="card">${h.sectionHead('Recent holds · all India', 'static, newest first')}${holdList(rec, null, false)}</section>`;
  }

  // ---------------------------------------------------------------- map overlays
  function overlays(s, T) {
    const live = [];
    if (s && !App.replay) {
      for (const x of s.holdsAt(T)) {
        const p = x.lat != null ? [x.lat, x.lon] : x.path?.length ? x.path[x.path.length - 1] : null;
        if (p) live.push({ ...x, lat: p[0], lon: p[1], apt: x.apt || App.home.icao });
      }
    }
    const holds = App.store.holds().filter(x => x.path?.length || x.lat != null).slice(0, 300);
    const info = App.store.airport(App.focus.icao);
    const routes = [...(info?.routes || [])];
    if (App.direct?.engine) for (const r of App.direct.engine.routes) if (r.apt === App.focus.icao) routes.push(r);
    return { live, holds, routes };
  }

  // ---------------------------------------------------------------- search
  function norm(s) { return String(s || '').toLowerCase().normalize('NFKD').replace(/[^a-z0-9 ]/g, ''); }

  function search(q, frame) {
    const nq = norm(q).trim();
    if (!nq) return [];
    const res = [];
    const words = nq.split(/\s+/);
    const hit = hay => words.every(w => hay.includes(w));
    // airports
    for (const a of App.airports) {
      const code = norm(`${a.iata || ''} ${a.icao}`);
      const hay = norm(`${a.iata || ''} ${a.icao} ${a.name} ${a.city || ''} ${a.region || ''}`);
      const exact = nq === norm(a.iata) || nq === norm(a.icao);
      if (exact || hit(hay)) res.push({ kind: 'airport', score: exact ? 0 : code.includes(nq) ? 1 : a.size === 'L' ? 2 : a.size === 'M' ? 3 : 4, a,
        label: `${a.iata || a.icao} · ${a.name}`, sub: [a.icao, a.city, a.region].filter(Boolean).join(' · ') });
    }
    // flights in the air now
    for (const f of frame) {
      if (!f.c) continue;
      const fn = flightNo(f.c);
      const hay = norm(`${f.c} ${fn || ''} ${(fn || '').replace(' ', '')} ${airlineOf(f.c) || ''} ${f.t || ''} ${typeName(f.t) || ''}`);
      if (norm(f.c).startsWith(nq) || (fn && norm(fn).replace(' ', '').startsWith(nq.replace(' ', ''))))
        res.push({ kind: 'flight', score: 1.5, f, label: `${f.c}${fn ? ` · ${fn}` : ''}`, sub: [airlineOf(f.c), typeName(f.t), altText(f.alt), f.ap ? `near ${aptLabel(f.ap)}` : null].filter(Boolean).join(' · ') });
      else if (words.length > 1 && hit(hay)) res.push({ kind: 'flight', score: 5, f, label: f.c, sub: [airlineOf(f.c), typeName(f.t)].filter(Boolean).join(' · ') });
    }
    // airlines and types present in the air now (or in the static store)
    const counts = { airline: {}, type: {} };
    for (const f of frame) { if (f.c) counts.airline[f.c.slice(0, 3)] = (counts.airline[f.c.slice(0, 3)] || 0) + 1; if (f.t) counts.type[f.t] = (counts.type[f.t] || 0) + 1; }
    for (const [code, [name]] of Object.entries(AIRLINES)) {
      if (hit(norm(`${code} ${name}`))) res.push({ kind: 'airline', score: counts.airline[code] ? 2.5 : 4.5, code, label: name, sub: `${code} · ${nf(counts.airline[code] || 0)} in the air on this map` });
    }
    const typeCodes = new Set([...Object.keys(counts.type)]);
    for (const code of typeCodes) {
      if (hit(norm(`${code} ${typeName(code)}`))) res.push({ kind: 'type', score: 2.6, code, label: typeName(code), sub: `${code} · ${nf(counts.type[code])} in the air on this map` });
    }
    // holds (live first, then recorded)
    if (/^hold/.test(nq)) {
      for (const x of App.store.holds().slice(0, 10)) res.push({ kind: 'hold', score: 3, x, label: `${x.c} held ${nf(x.min, 1)} min`, sub: `near ${aptLabel(x.apt)} · ${dayLabel(x.s)} ${hm(x.s)}` });
    } else {
      for (const x of App.store.holds()) if (norm(x.c).startsWith(nq)) res.push({ kind: 'hold', score: 4, x, label: `${x.c} held ${nf(x.min, 1)} min`, sub: `near ${aptLabel(x.apt)} · ${dayLabel(x.s)} ${hm(x.s)}` });
    }
    // navaids
    for (const n of App.navaids) {
      if (norm(n.id) === nq || (nq.length > 2 && hit(norm(`${n.id} ${n.name}`)))) res.push({ kind: 'navaid', score: norm(n.id) === nq ? 2 : 6, n, label: `${n.id} · ${n.name}`, sub: `${n.type}${n.freq ? ` · ${n.freq}` : ''}${n.apt ? ` · ${n.apt}` : ''}` });
    }
    res.sort((a, b) => a.score - b.score);
    return res.slice(0, 14);
  }

  const KIND_LABEL = { airport: 'Airport', flight: 'Flight', airline: 'Airline', type: 'Aircraft type', hold: 'Recorded hold', navaid: 'Navaid' };
  function resultsHTML(list) {
    if (!list.length) return '<li class="none">No match. Try an airport code (BLR), a city, a flight (6E2002), an airline or a type (A320neo).</li>';
    return list.map((r, k) => `<li role="option" id="qr-${k}" data-k="${k}" aria-selected="false"><span class="kind">${KIND_LABEL[r.kind]}</span><b>${esc(r.label)}</b><small>${esc(r.sub || '')}</small></li>`).join('');
  }

  // ---------------------------------------------------------------- chart dialog
  function localXY(apt, scale) {
    const kx = 111.32 * Math.cos(apt.lat * Math.PI / 180) / 1.852, ky = 110.57 / 1.852;
    return (lat, lon) => [(lon - apt.lon) * kx * scale, -(lat - apt.lat) * ky * scale];
  }

  function planSVG(apt, opts) {
    const R = opts.radius, W = 560, scale = (W / 2 - 24) / R;
    const xy = localXY(apt, scale);
    const P = (lat, lon) => xy(lat, lon).map(v => (v + W / 2).toFixed(1)).join(',');
    const inside = (lat, lon) => distNm(apt.lat, apt.lon, lat, lon) <= R * 1.05;
    let g = '';
    for (const nm of opts.rings) g += `<circle class="ring" cx="${W / 2}" cy="${W / 2}" r="${(nm * scale).toFixed(1)}"/><text class="lbl" x="${W / 2 + 3}" y="${(W / 2 - nm * scale - 3).toFixed(1)}">${nm} NM</text>`;
    if (opts.routes) for (const r of opts.routes) { const pts = r.pts.filter(p => inside(p[0], p[1])); if (pts.length > 1) g += `<polyline class="route" points="${pts.map(p => P(p[0], p[1])).join(' ')}"/>`; }
    if (opts.holds) for (const x of opts.holds) { const pts = (x.path || []).filter(p => inside(p[0], p[1])); if (pts.length > 1) g += `<polyline class="holdp" points="${pts.map(p => P(p[0], p[1])).join(' ')}"><title>${esc(x.c)} held ${nf(x.min, 1)} min</title></polyline>`; }
    if (opts.approaches) {
      for (const ap of approaches(apt.runways)) {
        const end = offset(ap.thr[0], ap.thr[1], ap.from, Math.min(R, 10) * 1.852);
        const active = opts.active?.has(ap.ident);
        g += `<line class="cl${active ? ' on' : ''}" x1="${P(...ap.thr).split(',')[0]}" y1="${P(...ap.thr).split(',')[1]}" x2="${P(...end).split(',')[0]}" y2="${P(...end).split(',')[1]}"/>`;
        for (let nm = 1; nm <= Math.min(R, 10); nm++) {
          const c = offset(ap.thr[0], ap.thr[1], ap.from, nm * 1.852), tk = nm % 5 === 0 ? 0.35 : 0.18;
          const a1 = offset(c[0], c[1], ap.from + 90, tk * 1.852), a2 = offset(c[0], c[1], ap.from - 90, tk * 1.852);
          g += `<line class="tick" x1="${P(...a1).split(',')[0]}" y1="${P(...a1).split(',')[1]}" x2="${P(...a2).split(',')[0]}" y2="${P(...a2).split(',')[1]}"/>`;
        }
        const lp = offset(ap.thr[0], ap.thr[1], ap.from, (Math.min(R, 10) + 1.2) * 1.852);
        const [lx, ly] = P(...lp).split(',');
        g += `<text class="rwlbl${active ? ' on' : ''}" x="${lx}" y="${ly}" text-anchor="middle">${esc(ap.ident)} · ${String(Math.round(ap.hdg)).padStart(3, '0')}°</text>`;
      }
    }
    for (const r of apt.runways || []) { const [x1, y1] = P(...r.a).split(','), [x2, y2] = P(...r.b).split(','); g += `<line class="rwy" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`; }
    const placed = [];
    if (opts.navaids) for (const n of navaidsNear(apt, R * 1.02)) {
      const [x, y0] = P(n.lat, n.lon).split(',').map(Number);
      let y = y0, ly = y0;
      while (placed.some(([px, py]) => Math.abs(px - x) < 70 && Math.abs(py - ly) < 24)) ly += 24;   // stack labels that would overlap
      placed.push([x, ly]);
      const sym = n.type.startsWith('VOR') || n.type === 'TACAN' ? `<polygon class="nav" points="${[0, 1, 2, 3, 4, 5].map(k => `${(x + 6 * Math.cos(k * Math.PI / 3)).toFixed(1)},${(y + 6 * Math.sin(k * Math.PI / 3)).toFixed(1)}`).join(' ')}"/>`
        : n.type.startsWith('NDB') ? `<circle class="nav ndb" cx="${x}" cy="${y}" r="6"/>` : `<rect class="nav" x="${x - 4}" y="${y - 4}" width="8" height="8"/>`;
      if (ly !== y0) g += `<line class="tick" x1="${x + 5}" y1="${y0 + 3}" x2="${x + 9}" y2="${ly - 6}"/>`;
      g += `${sym}<text class="lbl" x="${x + 9}" y="${ly - 2}">${esc(n.id)}</text><text class="lbl s" x="${x + 9}" y="${ly + 10}">${esc(n.freq || n.type)}</text>`;
    }
    if (opts.gates) for (const gt of opts.gates) { const [x, y] = P(gt.lat, gt.lon).split(','); g += `<path class="gate" d="M${x},${+y - 7}L${+x + 6},${+y + 5}L${+x - 6},${+y + 5}Z"/><text class="lbl" x="${+x + 9}" y="${y}">${esc(gt.name)} (${gt.n})</text>`; }
    if (opts.live) for (const a of opts.live) { const [x, y] = P(a.lat, a.lon).split(','); g += `<circle class="ac" cx="${x}" cy="${y}" r="3.5"/><text class="lbl" x="${+x + 6}" y="${+y - 5}">${esc(a.c || '')}</text>`; }
    g += `<g transform="translate(${W - 30} 34)"><path class="north" d="M0,-16 L6,4 L0,0 L-6,4 Z"/><text class="lbl" x="0" y="18" text-anchor="middle">N</text></g>`;
    return `<svg class="plan" viewBox="0 0 ${W} ${W}" role="img" aria-label="${esc(opts.title)}">${g}</svg>`;
  }

  /** Entry gates: where recorded arrivals crossed the 40 NM ring, grouped in 15° steps. Derived, not published. */
  function entryGates(apt, routes) {
    const bins = new Map();
    for (const r of routes) {
      const pts = r.pts || [];
      for (let k = 1; k < pts.length; k++) {
        const d0 = distNm(apt.lat, apt.lon, pts[k - 1][0], pts[k - 1][1]), d1 = distNm(apt.lat, apt.lon, pts[k][0], pts[k][1]);
        if (d0 >= 40 && d1 < 40) {
          const f = (d0 - 40) / Math.max(1e-6, d0 - d1);
          const lat = pts[k - 1][0] + (pts[k][0] - pts[k - 1][0]) * f, lon = pts[k - 1][1] + (pts[k][1] - pts[k - 1][1]) * f;
          const b = Math.round(bearing(apt.lat, apt.lon, lat, lon) / 15) * 15 % 360;
          const e = bins.get(b) || { n: 0, lat: 0, lon: 0, alts: [] };
          e.n += 1; e.lat += lat; e.lon += lon; if (pts[k][2] != null) e.alts.push(pts[k][2]);
          bins.set(b, e);
          break;
        }
      }
    }
    return [...bins.entries()].map(([b, e]) => {
      const alts = e.alts.sort((x, y) => x - y);
      return { brg: b, n: e.n, lat: e.lat / e.n, lon: e.lon / e.n, alt: alts.length ? alts[alts.length >> 1] : null, name: `${String(b).padStart(3, '0')}°/40` };
    }).sort((a, b) => b.n - a.n);
  }

  function chartData(apt) {
    const info = App.store.airport(apt.icao);
    const live = liveCovers(apt);
    const routes = [...(info?.routes || [])];
    if (App.direct?.engine) for (const r of App.direct.engine.routes) if (r.apt === apt.icao && !routes.some(x => x.c === r.c && Math.abs(x.ts - r.ts) < 60)) routes.push(r);
    const holds = [...(info?.holds || [])];
    const s = h.source();
    let liveAc = [], active = new Set();
    if (live && s) {
      const T = h.nowT();
      liveAc = aircraftFor(apt, s.frame(T)).filter(a => a.dist < 25);
      const rw = s.airports?.[apt.icao]?.rw || (apt.icao === App.home.icao ? s.kpisAt(T, s.frame(T)).arr_runway : null);
      if (rw) active.add(rw);
      for (const x of s.holdsAt(T)) if ((x.apt || App.home.icao) === apt.icao && x.path) holds.push({ ...x, min: (x.e - x.s) / 60 });
    } else if (info?.rw) active.add(info.rw);
    return { info, live, routes, holds, liveAc, active };
  }

  function glideTable(apt) {
    const apps = approaches(apt.runways);
    if (!apps.length) return '';
    const nms = [2, 3, 4, 5, 6, 8, 10];
    return `<div class="tbl"><table><thead><tr><th>Runway</th><th>Final course</th>${nms.map(n => `<th>${n} NM</th>`).join('')}</tr></thead><tbody>
      ${apps.map(p => `<tr><td><b>${esc(p.ident)}</b></td><td>${String(Math.round(p.hdg)).padStart(3, '0')}°T</td>${nms.map(n => `<td>${nf(Math.round((apt.elevation_ft + n * FT_PER_NM_3DEG) / 10) * 10)}</td>`).join('')}</tr>`).join('')}
      </tbody></table></div><p class="note">Altitude (ft, above mean sea level) on a 3° glide path to the runway threshold, from the airport elevation of ${nf(apt.elevation_ft)} ft. Real procedures may use other angles, step-downs and threshold crossing heights.</p>`;
  }

  function chartHTML(apt, tab) {
    const d = chartData(apt);
    const asOf = d.live ? `<span class="chip live">${App.liveKind === 'sim' ? 'Simulated live' : 'Live'}</span>` : `<span class="chip">Static${d.info?.seen ? ` · ${esc(ago(d.info.seen))}` : ''}</span>`;
    const tabs = [['approach', 'Approach'], ['navaids', 'Navaids & waypoints'], ['routes', 'Routes']];
    let body = '';
    if (tab === 'approach') {
      const finals = d.liveAc.filter(a => a.ph === PH.ARR && a.dist < 15 && a.alt != null && a.alt < 6000).sort((a, b) => a.dist - b.dist);
      body = `<div class="chart-grid"><div>${planSVG(apt, { radius: 15, rings: [5, 10, 15], approaches: true, navaids: true, holds: d.holds, active: d.active, live: d.live ? d.liveAc : null, title: `Approach plan of ${apt.name}` })}</div>
        <div><h3>Runway in use</h3><p>${d.active.size ? `<b>${[...d.active].map(esc).join(', ')}</b> ${d.live ? '(from live landings)' : '(when last recorded)'}` : '<span class="note">Not known yet: no landings recorded.</span>'}</p>
        ${d.live ? `<h3>On final now</h3>${finals.length ? `<ul class="list compact">${finals.map(a => `<li class="kv"><b>${esc(a.c || '?')}</b><span>${esc(typeName(a.t) || '')} · ${nf(a.dist, 1)} NM · ${altText(a.alt)}</span></li>`).join('')}</ul>` : '<p class="empty">Nobody within 15 NM on approach.</p>'}` : ''}
        <h3>3° glide path</h3>${glideTable(apt)}</div></div>`;
    } else if (tab === 'navaids') {
      const navs = navaidsNear(apt, 60);
      const gates = entryGates(apt, d.routes);
      body = `<div class="chart-grid"><div>${planSVG(apt, { radius: 45, rings: [10, 20, 40], navaids: true, gates, approaches: false, title: `Navaids around ${apt.name}` })}</div>
        <div><h3>Radio navaids within 60 NM</h3>${navs.length ? `<div class="tbl"><table><thead><tr><th>Ident</th><th>Type</th><th>Frequency</th><th>From airport</th></tr></thead><tbody>${navs.map(n => `<tr><td><b>${esc(n.id)}</b><br><span class="note">${esc(n.name)}</span></td><td>${esc(n.type)}</td><td>${esc(n.freq || '–')}</td><td>${dirFrom(apt, n.lat, n.lon)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">None in the open data.</p>'}
        <h3>Observed entry gates</h3>${gates.length ? `<div class="tbl"><table><thead><tr><th>Gate</th><th>Arrivals</th><th>Median altitude</th></tr></thead><tbody>${gates.map(g => `<tr><td><b>${esc(g.name)}</b><br><span class="note">${g.lat.toFixed(3)}, ${g.lon.toFixed(3)}</span></td><td>${g.n}</td><td>${altText(g.alt)}</td></tr>`).join('')}</tbody></table></div><p class="note">Where recorded arrivals crossed the 40 NM ring, grouped every 15°. Derived from ADS-B tracks: these are not published waypoints.</p>` : '<p class="empty">No arrivals recorded yet. Connect live and keep the page open while flights land here.</p>'}
        <p class="note">Named RNAV waypoints, STARs and SIDs are published in the AIP and are not part of the open data used here.</p></div></div>`;
    } else {
      const by = {};
      for (const r of d.routes) { const k = r.sector || '?'; (by[k] ||= []).push(r); }
      const rows = SECTOR_ORDER.filter(k => by[k]).map(k => {
        const rs = by[k], rws = {};
        for (const r of rs) if (r.rw) rws[r.rw] = (rws[r.rw] || 0) + 1;
        const types = {}; for (const r of rs) if (r.t) types[r.t] = (types[r.t] || 0) + 1;
        return `<tr><td><b>From the ${k}</b></td><td>${rs.length}</td><td>${Object.entries(rws).sort((a, b) => b[1] - a[1]).map(([w, n]) => `${esc(w)} (${n})`).join(', ') || '–'}</td><td>${Object.entries(types).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([t]) => esc(typeShort(t))).join(', ')}</td></tr>`;
      }).join('');
      body = `<div class="chart-grid"><div>${planSVG(apt, { radius: 60, rings: [20, 40, 60], routes: d.routes, holds: d.holds, approaches: false, title: `Recorded arrival routes into ${apt.name}` })}</div>
        <div><h3>Arrival routes by direction</h3>${rows ? `<div class="tbl"><table><thead><tr><th>Entry</th><th>Arrivals</th><th>Runway</th><th>Types</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="empty">No completed arrivals recorded here yet.</p>'}
        <h3>Recent arrivals</h3>${d.routes.length ? `<ul class="list compact">${d.routes.slice(0, 10).map(r => `<li class="kv"><b>${esc(r.c)}</b><span>${esc(typeName(r.t) || '')} · from the ${esc(r.sector)} · RWY ${esc(r.rw || '?')} · ${dayLabel(r.ts)} ${hm(r.ts)}</span></li>`).join('')}</ul>` : ''}
        <p class="note">Routes are the tracks aircraft actually flew to land here, recorded from ADS-B ${d.live ? 'in this live session and earlier ones' : 'in earlier live sessions'}. Blue lines are arrivals, orange lines are holds.</p></div></div>`;
    }
    return `<div class="dlg-h"><div><p class="eyebrow">${esc(apt.icao)}${apt.iata ? ` · ${esc(apt.iata)}` : ''} ${asOf}</p><h2>${esc(apt.name)}</h2></div>
        <button class="x" data-act="chart-close" aria-label="Close">&times;</button></div>
      <div class="dlg-tabs" role="tablist">${tabs.map(([k, l]) => `<button role="tab" data-act="chart" data-tab="${k}" aria-selected="${k === tab}">${l}</button>`).join('')}</div>
      <div class="dlg-b">${body}</div>
      <p class="warn"><b>Not for navigation.</b> A schematic built from open runway and navaid data (OurAirports) and recorded ADS-B tracks. Official approach charts, STARs and SIDs for Indian airports are in the AAI eAIP: <a href="${AIP_URL}" rel="noopener" target="_blank">aim-india.aai.aero</a> (AD 2 · ${esc(apt.icao)}).</p>`;
  }

  /** Coming in / departing / mix for an airport the live source covers, without the header. */
  function trafficOnly(apt, T, frame, s) {
    return airportPanel(apt, T, frame, s, { kpis: false }).replace(header(apt, true), '');
  }

  return { airportPanel, trafficOnly, header, indiaHolds, reference, overlays, search, resultsHTML, chartHTML, liveCovers, aircraftFor, aptLabel };
}
