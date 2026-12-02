// Canvas world map: coastlines, airports, navaids, approach paths, recorded holds and routes, trails and aircraft.
// Web Mercator, scaled so one unit is one kilometre at the home airport's latitude. No tiles and no network
// requests beyond the site's own JSON, so it works offline, on any static host and inside sandboxes.

const KM_PER_NM = 1.852;
const R = 6371.0088;
const D2R = Math.PI / 180;
const MIN_S = 0.018, MAX_S = 90;         // pixels per km
const PLANE = new Path2D('M0,-10 L1.5,-7.6 L1.5,-2.4 L9.4,2.6 L9.4,4.4 L1.5,2.2 L1.2,7 L3.8,8.9 L3.8,10.2 L0,9.2 L-3.8,10.2 L-3.8,8.9 L-1.2,7 L-1.5,2.2 L-9.4,4.4 L-9.4,2.6 L-1.5,-2.4 L-1.5,-7.6 Z');
const PH_VARS = ['--ph-other', '--s1', '--s3', '--s2', '--ph-ground'];
const mercY = lat => R * Math.log(Math.tan(Math.PI / 4 + (Math.max(-85, Math.min(85, lat)) * D2R) / 2));

/** Point d km from (lat, lon) along a true bearing (flat-earth step, fine below ~50 km). */
export function offset(lat, lon, brg, dKm) {
  return [lat + (dKm * Math.cos(brg * D2R)) / 110.57, lon + (dKm * Math.sin(brg * D2R)) / (111.32 * Math.cos(lat * D2R))];
}
function brgOf(a, b) {
  const y = Math.sin((b[1] - a[1]) * D2R) * Math.cos(b[0] * D2R);
  const x = Math.cos(a[0] * D2R) * Math.sin(b[0] * D2R) - Math.sin(a[0] * D2R) * Math.cos(b[0] * D2R) * Math.cos((b[1] - a[1]) * D2R);
  return ((Math.atan2(y, x) / D2R) + 360) % 360;
}
/** Runway ends as approaches: threshold, landing heading, and the direction the approach comes from. */
export function approaches(runways) {
  const out = [];
  for (const r of runways || []) {
    const [x, y] = String(r.name).split('/');
    const hab = brgOf(r.a, r.b), hba = brgOf(r.b, r.a);
    out.push({ ident: x, thr: r.a, hdg: hab, from: hba, rw: r.name });
    if (y) out.push({ ident: y, thr: r.b, hdg: hba, from: hab, rw: r.name });
  }
  return out;
}

export class MapView {
  constructor(canvas, { lat, lon, runways = [], rings = [40, 100], iata = '' }) {
    this.cv = canvas;
    this.ctx = canvas.getContext('2d');
    this.lat0 = lat; this.lon0 = lon;
    this.k = Math.cos(lat * D2R);
    this.my0 = mercY(lat);
    this.rings = rings;
    this.refs = [];
    this.world = null; this.detail = []; this.region = null;
    this.apts = []; this.navaids = [];
    this.overlays = { holds: [], live: [], routes: [] };
    this.layers = { trails: true, airports: true, navaids: false, approaches: true, holds: true, routes: true };
    this.activeRunways = new Set();
    this.filter = null;
    this.view = { cx: 0, cy: 0, s: 1 };
    this.w = 0; this.h = 0; this.dpr = 1;
    this.aircraft = []; this.trails = new Map(); this.highlights = [];
    this.selected = null; this.focusLabels = new Set();
    this.onSelect = () => {}; this.onAirport = () => {}; this.onHold = () => {};
    this.pointers = new Map(); this.pinch = null; this.moved = 0; this.lastTap = 0;
    this.anim = null;
    this.dirty = true; this.fitted = false;
    this.setFocus({ lat, lon, iata, runways });
    this.readColors();
    this.bind();
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    this.resize();
  }

  proj(lat, lon) { return [(lon - this.lon0) * D2R * R * this.k, -(mercY(lat) - this.my0) * this.k]; }
  unproj(x, y) {
    const lon = this.lon0 + x / (R * this.k * D2R);
    const lat = (2 * Math.atan(Math.exp((this.my0 - y / this.k) / R)) - Math.PI / 2) / D2R;
    return [lat, lon];
  }
  screen(x, y) { return [this.w / 2 + (x - this.view.cx) * this.view.s, this.h / 2 + (y - this.view.cy) * this.view.s]; }
  km(X, Y) { return [this.view.cx + (X - this.w / 2) / this.view.s, this.view.cy + (Y - this.h / 2) / this.view.s]; }
  ll(lat, lon) { return this.screen(...this.proj(lat, lon)); }
  /** Map units per km at a latitude (Mercator stretches with 1 / cos(lat)). */
  unitsPerKm(lat) { return this.k / Math.cos(lat * D2R); }
  center() { return this.unproj(this.view.cx, this.view.cy); }

  readColors() {
    const cs = getComputedStyle(document.documentElement);
    const g = v => cs.getPropertyValue(v).trim();
    this.c = { sea: g('--map-sea'), land: g('--map-land'), coast: g('--map-coast'), ring: g('--map-ring'), label: g('--map-label'),
      halo: g('--map-halo'), ink: g('--ink'), ink2: g('--ink-2'), surface: g('--surface'), edge: g('--icon-edge'),
      hold: g('--s2'), arr: g('--s1'), dep: g('--s3'), crit: g('--crit'), ph: PH_VARS.map(g) };
    this.dirty = true;
  }

  landPath(polys) {
    const p = new Path2D();
    for (const poly of polys || []) {
      poly.forEach(([lon, lat], i) => { const [x, y] = this.proj(lat, lon); i ? p.lineTo(x, y) : p.moveTo(x, y); });
      p.closePath();
    }
    return p;
  }

  rectOf(w, s, e, n) { const [x0, y0] = this.proj(n, w), [x1, y1] = this.proj(s, e); return [x0, y0, x1, y1]; }

  /** Whole-world land plus more detailed land for boxes (data/world.json). */
  setWorld(wd) {
    this.world = this.landPath(wd.world);
    this.detail = (wd.detail || []).map(d => ({ path: this.landPath(d.land), rect: this.rectOf(...d.bbox) }));
    this.dirty = true;
  }

  /** The detailed coastline around the home airport (data/basemap.json) and its neighbour airports. */
  setBasemap(bm) {
    let w = 180, e = -180, s = 90, n = -90;
    for (const poly of bm.land || []) for (const [lon, lat] of poly) { w = Math.min(w, lon); e = Math.max(e, lon); s = Math.min(s, lat); n = Math.max(n, lat); }
    if (bm.land?.length) this.region = { path: this.landPath(bm.land), rect: this.rectOf(w, s, e, n) };
    this.refs = (bm.airports || []).map(a => ({ iata: a.iata, xy: this.proj(a.lat, a.lon) }));
    this.dirty = true;
  }

  setAirports(list) {
    this.apts = list.map(a => ({ ...a, xy: this.proj(a.lat, a.lon), apps: approaches(a.runways),
      rw: (a.runways || []).map(r => ({ a: this.proj(r.a[0], r.a[1]), b: this.proj(r.b[0], r.b[1]) })) }));
    this.dirty = true;
  }

  setNavaids(list) { this.navaids = list.map(n => ({ ...n, xy: this.proj(n.lat, n.lon) })); this.dirty = true; }

  setFocus(apt) {
    this.focus = { ...apt, xy: this.proj(apt.lat, apt.lon), apps: approaches(apt.runways),
      rw: (apt.runways || []).map(r => ({ name: r.name, a: this.proj(r.a[0], r.a[1]), b: this.proj(r.b[0], r.b[1]) })) };
    this.iata = apt.iata || apt.icao || '';
    this.dirty = true;
  }

  setOverlays(o) { this.overlays = { holds: o.holds || [], live: o.live || [], routes: o.routes || [] }; this.dirty = true; }

  resize() {
    const r = this.cv.parentElement.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.w = r.width; this.h = r.height;
    this.cv.width = Math.round(r.width * this.dpr); this.cv.height = Math.round(r.height * this.dpr);
    if (!this.fitted) { this.fit(); this.fitted = true; }
    this.dirty = true;
  }

  scaleFor(nm, lat) { return Math.max(MIN_S, Math.min(MAX_S, Math.min(this.w, this.h) / (2 * nm * KM_PER_NM * this.unitsPerKm(lat)))); }

  /** Frame the focus airport's terminal area. */
  fit(nm) {
    const f = this.focus;
    const r = nm || (this.w < 600 ? 62 : 104);
    this.anim = null;
    this.view = { cx: f.xy[0], cy: f.xy[1], s: this.scaleFor(r, f.lat) };
    this.dirty = true;
  }

  fitBox(w, s, e, n, animate = true) {
    const [x0, y0] = this.proj(n, w), [x1, y1] = this.proj(s, e);
    const sc = Math.max(MIN_S, Math.min(MAX_S, Math.min(this.w / (x1 - x0), this.h / (y1 - y0)) * 0.95));
    this.goTo((x0 + x1) / 2, (y0 + y1) / 2, sc, animate);
  }
  fitIndia() { this.fitBox(67.5, 6, 97.5, 36); }
  fitWorld() { this.fitBox(-170, -58, 190, 78); }

  /** Fly to a point, optionally to a zoom given as a radius in NM. */
  flyTo(lat, lon, nm) {
    const [x, y] = this.proj(lat, lon);
    this.goTo(x, y, nm ? this.scaleFor(nm, lat) : this.view.s, true);
  }

  goTo(cx, cy, s, animate) {
    if (!animate || matchMedia('(prefers-reduced-motion: reduce)').matches) { this.view = { cx, cy, s }; this.clampView(); this.dirty = true; return; }
    this.anim = { from: { ...this.view }, to: { cx, cy, s }, t0: performance.now(), dur: 750 };
    this.dirty = true;
  }

  step() {
    const a = this.anim;
    if (!a) return;
    const u = Math.min(1, (performance.now() - a.t0) / a.dur);
    const e = u < 0.5 ? 4 * u * u * u : 1 - (-2 * u + 2) ** 3 / 2;
    const ls = Math.log(a.from.s) + (Math.log(a.to.s) - Math.log(a.from.s)) * e;
    this.view = { cx: a.from.cx + (a.to.cx - a.from.cx) * e, cy: a.from.cy + (a.to.cy - a.from.cy) * e, s: Math.exp(ls) };
    if (u >= 1) this.anim = null;
    this.clampView();
    this.dirty = true;
  }

  zoomAt(X, Y, f) {
    this.anim = null;
    const [x, y] = this.km(X, Y);
    const s = Math.max(MIN_S, Math.min(MAX_S, this.view.s * f));
    this.view = { s, cx: x - (X - this.w / 2) / s, cy: y - (Y - this.h / 2) / s };
    this.clampView();
    this.dirty = true;
  }

  zoomBy(f) { this.zoomAt(this.w / 2, this.h / 2, f); }

  centerOn(lat, lon, minScale) {
    this.anim = null;
    const [x, y] = this.proj(lat, lon);
    this.view.cx = x; this.view.cy = y;
    if (minScale && this.view.s < minScale) this.view.s = minScale;
    this.clampView();
    this.dirty = true;
  }

  clampView() {
    const [x0] = this.proj(0, -180), [x1] = this.proj(0, 180);
    const [, y0] = this.proj(82, 0), [, y1] = this.proj(-70, 0);
    this.view.cx = Math.max(x0, Math.min(x1, this.view.cx));
    this.view.cy = Math.max(y0, Math.min(y1, this.view.cy));
  }

  bind() {
    const cv = this.cv;
    const pos = e => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    cv.addEventListener('pointerdown', e => {
      cv.setPointerCapture(e.pointerId);
      const [x, y] = pos(e);
      this.anim = null;
      this.pointers.set(e.pointerId, { x, y });
      if (this.pointers.size === 1) this.moved = 0;
      if (this.pointers.size === 2) this.pinch = this.pinchState();
    });
    cv.addEventListener('pointermove', e => {
      const p = this.pointers.get(e.pointerId);
      if (!p) return;
      const [x, y] = pos(e);
      const dx = x - p.x, dy = y - p.y;
      p.x = x; p.y = y;
      if (this.pointers.size === 1) {
        this.view.cx -= dx / this.view.s; this.view.cy -= dy / this.view.s;
        this.moved += Math.abs(dx) + Math.abs(dy);
        this.clampView();
      } else if (this.pointers.size === 2 && this.pinch) {
        const st = this.pinchState();
        this.view.cx -= (st.x - this.pinch.x) / this.view.s; this.view.cy -= (st.y - this.pinch.y) / this.view.s;
        if (this.pinch.d > 0) this.zoomAt(st.x, st.y, st.d / this.pinch.d);
        this.pinch = st; this.moved += 20;
      }
      this.dirty = true;
    });
    const end = e => {
      const had = this.pointers.has(e.pointerId);
      this.pointers.delete(e.pointerId);
      if (this.pointers.size < 2) this.pinch = null;
      if (had && e.type === 'pointerup' && this.moved < 8 && this.pointers.size === 0) {
        const [x, y] = pos(e);
        const now = performance.now();
        if (now - this.lastTap < 300) { this.zoomAt(x, y, 2); this.lastTap = 0; return; }
        this.lastTap = now;
        this.tap(x, y);
      }
    };
    cv.addEventListener('pointerup', end);
    cv.addEventListener('pointercancel', end);
    cv.addEventListener('wheel', e => { e.preventDefault(); const [x, y] = pos(e); this.zoomAt(x, y, Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0018))); }, { passive: false });
    cv.addEventListener('keydown', e => {
      const k = { ArrowLeft: [-40, 0], ArrowRight: [40, 0], ArrowUp: [0, -40], ArrowDown: [0, 40] }[e.key];
      if (k) { this.view.cx += k[0] / this.view.s; this.view.cy += k[1] / this.view.s; this.clampView(); this.dirty = true; e.preventDefault(); }
      if (e.key === '+' || e.key === '=') this.zoomBy(1.4);
      if (e.key === '-') this.zoomBy(1 / 1.4);
    });
    cv.tabIndex = 0;
  }

  pinchState() {
    const [a, b] = [...this.pointers.values()];
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, d: Math.hypot(a.x - b.x, a.y - b.y) };
  }

  tap(X, Y) {
    let best = null, bd = 24 * 24;
    for (const a of this.aircraft) {
      const [x, y] = this.ll(a.lat, a.lon);
      const d = (x - X) ** 2 + (y - Y) ** 2;
      if (d < bd) { bd = d; best = a; }
    }
    if (best) { this.onSelect(best.i); return; }
    for (const h of this.overlays.live) {
      const [x, y] = this.ll(h.lat, h.lon);
      if ((x - X) ** 2 + (y - Y) ** 2 < 16 * 16) { this.onHold(h); return; }
    }
    let ap = null; bd = 14 * 14;
    for (const a of this.visibleAirports()) {
      const [x, y] = this.screen(...a.xy);
      const d = (x - X) ** 2 + (y - Y) ** 2;
      if (d < bd) { bd = d; ap = a; }
    }
    if (ap) { this.onAirport(ap); return; }
    this.onSelect(null);
  }

  visibleAirports() {
    const S = this.view.s;
    if (!this.layers.airports) return [];
    return this.apts.filter(a => a.size === 'L' || (a.size === 'M' && S > 0.1) || S > 0.45 || a.icao === this.focus.icao);
  }

  setFrame(aircraft, trails, highlights) {
    this.aircraft = aircraft;
    this.trails = trails || new Map();
    this.highlights = highlights || [];
    this.dirty = true;
  }

  onScreen(x, y, m = 20) { return x > -m && y > -m && x < this.w + m && y < this.h + m; }

  drawLand(path, rect) {
    const { ctx, dpr, view } = this;
    const S = view.s;
    ctx.save();
    if (rect) { // clip just inside the box so the cut edges of the clipped polygons do not show as coastline
      const [x0, y0] = this.screen(rect[0], rect[1]), [x1, y1] = this.screen(rect[2], rect[3]);
      if (x1 < 0 || y1 < 0 || x0 > this.w || y0 > this.h) { ctx.restore(); return; }
      ctx.beginPath(); ctx.rect(x0 + 1.5, y0 + 1.5, x1 - x0 - 3, y1 - y0 - 3); ctx.clip();
      ctx.fillStyle = this.c.sea; ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    }
    ctx.setTransform(dpr * S, 0, 0, dpr * S, dpr * (this.w / 2 - view.cx * S), dpr * (this.h / 2 - view.cy * S));
    ctx.fillStyle = this.c.land; ctx.fill(path);
    ctx.lineWidth = 1 / S; ctx.strokeStyle = this.c.coast; ctx.stroke(path);
    ctx.restore();
  }

  draw() {
    this.step();
    if (!this.dirty || this.w < 2) return;
    this.dirty = this.anim != null;
    const { ctx, c, dpr, view } = this;
    const S = view.s;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = c.sea; ctx.fillRect(0, 0, this.w, this.h);
    if (this.world) this.drawLand(this.world, null);
    if (S > 0.05) for (const d of this.detail) this.drawLand(d.path, d.rect);
    if (this.region && S > 0.35) this.drawLand(this.region.path, this.region.rect);
    if (!this.world && this.region) this.drawLand(this.region.path, null);

    const f = this.focus;
    const [ax, ay] = this.screen(...f.xy);
    // range rings around the focus airport
    ctx.font = '11px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
    const upk = this.unitsPerKm(f.lat);
    if (S > 0.08) {
      for (const nm of this.rings) {
        const r = nm * KM_PER_NM * upk * S;
        ctx.setLineDash([4, 5]); ctx.lineWidth = 1; ctx.strokeStyle = c.ring;
        ctx.beginPath(); ctx.arc(ax, ay, r, 0, Math.PI * 2); ctx.stroke();
        ctx.setLineDash([]);
        if (r > 30) this.text(`${nm} NM`, ax, ay - r - 3, c.label);
      }
    }
    ctx.setLineDash([]);
    // recorded routes and holds (static store or this live session)
    if (this.layers.routes && S > 0.12) {
      ctx.save(); ctx.lineJoin = 'round'; ctx.lineCap = 'round'; ctx.strokeStyle = c.arr; ctx.globalAlpha = 0.28; ctx.lineWidth = 1.3;
      for (const r of this.overlays.routes) this.polyline(r.pts);
      ctx.restore();
    }
    if (this.layers.holds) {
      ctx.save(); ctx.lineJoin = 'round'; ctx.strokeStyle = c.hold; ctx.fillStyle = c.hold;
      for (const h of this.overlays.holds) {
        if (S > 0.3 && h.path?.length > 2) { ctx.globalAlpha = 0.35; ctx.lineWidth = 1.6; this.polyline(h.path); }
        else if (h.lat != null) { const [x, y] = this.ll(h.lat, h.lon); if (this.onScreen(x, y)) { ctx.globalAlpha = 0.45; this.stadium(x, y, 9, 5, false); } }
      }
      ctx.restore();
    }
    // approach paths: extended centrelines, 10 NM with a tick each mile
    if (this.layers.approaches) {
      if (S > 0.5) this.drawApproaches(f);
      if (S > 2.5) for (const a of this.apts) if (a.icao !== f.icao) { const [x, y] = this.screen(...a.xy); if (this.onScreen(x, y, 300)) this.drawApproaches(a); }
    }
    // navaids
    if (this.layers.navaids && S > 0.35) {
      ctx.save(); ctx.font = '600 10px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      for (const n of this.navaids) {
        const [x, y] = this.screen(...n.xy);
        if (!this.onScreen(x, y)) continue;
        ctx.strokeStyle = c.ink2; ctx.fillStyle = c.ink2; ctx.lineWidth = 1.3;
        if (n.type.startsWith('VOR') || n.type === 'TACAN') this.hexagon(x, y, 5);
        else if (n.type.startsWith('NDB')) { ctx.setLineDash([1.5, 2]); ctx.beginPath(); ctx.arc(x, y, 5, 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]); ctx.beginPath(); ctx.arc(x, y, 1.4, 0, Math.PI * 2); ctx.fill(); }
        else ctx.strokeRect(x - 3.5, y - 3.5, 7, 7);
        if (S > 1) this.text(n.id, x + 8, y, c.ink2);
      }
      ctx.restore();
    }
    // airports
    const placed = [];
    if (this.apts.length) this.drawAirports(placed);
    else {
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      for (const r of this.refs) {
        const [x, y] = this.screen(...r.xy);
        if (!this.onScreen(x, y)) continue;
        ctx.fillStyle = c.label; ctx.fillRect(x - 2.5, y - 2.5, 5, 5);
        this.text(r.iata, x + 6, y, c.label);
      }
    }
    // highlighted paths (holds, diversions, the selected flight)
    for (const h of this.highlights) this.path(h);
    // trails
    if (this.layers.trails && S > 0.1) {
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      for (const [icao, pts] of this.trails) {
        if (pts.length < 2) continue;
        const sel = icao === this.selected;
        ctx.lineWidth = sel ? 2.4 : 1.5;
        ctx.globalAlpha = sel ? 0.95 : 0.55;
        let run = null;
        for (let k = 0; k < pts.length; k++) {
          const p = pts[k];
          const [x, y] = this.ll(p[0], p[1]);
          const ph = p[2] ?? 0;
          if (!run || run.ph !== ph) {
            if (run) { ctx.lineTo(x, y); ctx.stroke(); }
            ctx.strokeStyle = c.ph[ph] || c.ph[0];
            ctx.beginPath(); ctx.moveTo(x, y);
            run = { ph };
          } else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    // runways: the focus airport, and every airport once zoomed in
    ctx.strokeStyle = c.ink; ctx.lineWidth = Math.max(2.5, Math.min(7, 0.06 * S * 1.2));
    if (S > 0.25) for (const r of f.rw) this.seg(r.a, r.b);
    if (S > 1.2) {
      ctx.lineWidth = Math.max(2, Math.min(6, 0.06 * S));
      for (const a of this.apts) if (a.icao !== f.icao) { const [x, y] = this.screen(...a.xy); if (this.onScreen(x, y, 60)) for (const r of a.rw) this.seg(r.a, r.b); }
    }
    if (S > 0.25 || !this.apts.length) {
      ctx.font = '600 12px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'left'; ctx.textBaseline = 'bottom';
      this.text(this.iata, ax + 9, ay + 13, c.ink);
    }
    // holds in progress: always marked, at any zoom, so they can be found from the India view
    if (this.layers.holds) {
      ctx.save(); ctx.fillStyle = c.hold; ctx.strokeStyle = c.halo;
      for (const h of this.overlays.live) {
        if (h.path?.length > 2 && S > 0.3) { ctx.save(); ctx.globalAlpha = 0.8; ctx.lineWidth = 2.2; ctx.strokeStyle = c.hold; this.polyline(h.path); ctx.restore(); }
        const [x, y] = this.ll(h.lat, h.lon);
        if (this.onScreen(x, y)) { ctx.globalAlpha = 1; ctx.lineWidth = 2; this.stadium(x, y, 13, 7.5, true); }
      }
      ctx.restore();
    }
    // aircraft
    const size = Math.max(13, Math.min(20, 9 + S * 0.9));
    const labelled = [];
    const small = S < 0.16;
    for (const a of this.aircraft) {
      const [x, y] = this.ll(a.lat, a.lon);
      if (!this.onScreen(x, y, 30)) continue;
      const col = c.ph[a.ph] || c.ph[0];
      const dim = this.filter && !this.filter(a);
      ctx.globalAlpha = dim ? 0.18 : 1;
      if (a.ph === 4) {
        ctx.fillStyle = col; ctx.beginPath(); ctx.arc(x, y, S > 6 ? 3.2 : 2.2, 0, Math.PI * 2); ctx.fill();
      } else if (small) {
        ctx.save(); ctx.translate(x, y); ctx.rotate(((a.trk ?? 0) * Math.PI) / 180);
        ctx.fillStyle = col; ctx.beginPath(); ctx.moveTo(0, -4.5); ctx.lineTo(3.2, 3.5); ctx.lineTo(-3.2, 3.5); ctx.closePath(); ctx.fill();
        ctx.restore();
      } else {
        ctx.save(); ctx.translate(x, y); ctx.rotate(((a.trk ?? 0) * Math.PI) / 180);
        const k = size / 20; ctx.scale(k, k);
        ctx.lineWidth = 1.6 / k; ctx.strokeStyle = c.edge; ctx.stroke(PLANE);
        ctx.fillStyle = col; ctx.fill(PLANE);
        ctx.restore();
      }
      ctx.globalAlpha = 1;
      if (a.i === this.selected) {
        ctx.strokeStyle = c.ink; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, small ? 8 : size * 0.8, 0, Math.PI * 2); ctx.stroke();
      }
      const match = this.filter && this.filter(a);
      const wants = a.i === this.selected || (a.ph === 3 && S > 0.2) || this.focusLabels.has(a.c) || (match && S > 0.2) || (S > 1.6 && a.ph !== 4 && !dim) || (S > 7);
      if (wants && a.c) labelled.push({ a, x, y, pri: a.i === this.selected ? 0 : this.focusLabels.has(a.c) || match ? 1 : a.ph === 3 ? 2 : 3 });
    }
    labelled.sort((p, q) => p.pri - q.pri);
    ctx.font = '600 11.5px system-ui, -apple-system, sans-serif'; ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
    for (const { a, x, y, pri } of labelled) {
      const alt = a.ph === 4 ? 'gnd' : a.alt == null ? '' : a.alt >= 10000 ? `FL${String(Math.round(a.alt / 100)).padStart(3, '0')}` : `${Math.round(a.alt / 100) * 100} ft`;
      const label = [a.c, S > 3 && a.t ? a.t : '', alt].filter(Boolean).join('  ');
      const w = ctx.measureText(label).width + 6;
      const off = small ? 7 : size * 0.6;
      const box = [x + off, y - 8, w, 16];
      if (pri > 1 && placed.some(b => box[0] < b[0] + b[2] && box[0] + box[2] > b[0] && box[1] < b[1] + b[3] && box[1] + box[3] > b[1])) continue;
      placed.push(box);
      this.text(label, box[0] + 3, y, pri === 0 ? c.ink : c.label);
    }
  }

  drawAirports(placed) {
    const { ctx, c } = this;
    const S = this.view.s;
    const holdsAt = new Map();
    for (const h of this.overlays.live) if (h.apt) holdsAt.set(h.apt, (holdsAt.get(h.apt) || 0) + 1);
    const list = this.visibleAirports().sort((a, b) => 'LMS'.indexOf(a.size) - 'LMS'.indexOf(b.size));
    ctx.font = '600 11px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
    for (const a of list) {
      const [x, y] = this.screen(...a.xy);
      if (!this.onScreen(x, y)) continue;
      const focus = a.icao === this.focus.icao;
      const sz = a.size === 'L' ? 6 : a.size === 'M' ? 4.6 : 3.6;
      if (S < 0.25 || !focus) {
        ctx.fillStyle = focus ? c.ink : c.label; ctx.strokeStyle = c.halo; ctx.lineWidth = 2;
        ctx.strokeRect(x - sz / 2, y - sz / 2, sz, sz); ctx.fillRect(x - sz / 2, y - sz / 2, sz, sz);
      }
      if (focus && S < 0.25) { ctx.strokeStyle = c.ink; ctx.lineWidth = 1.6; ctx.beginPath(); ctx.arc(x, y, 8, 0, Math.PI * 2); ctx.stroke(); }
      const nh = holdsAt.get(a.icao);
      if (nh) { ctx.fillStyle = c.hold; ctx.beginPath(); ctx.arc(x + 6, y - 6, 4.5, 0, Math.PI * 2); ctx.fill(); }
      const showLabel = focus ? S < 0.25 : (a.size === 'L' && S > 0.06) || (a.size === 'M' && S > 0.3) || S > 1;
      if (!showLabel) continue;
      const label = a.iata || a.icao;
      const w = ctx.measureText(label).width + 6;
      const box = [x + 6, y - 8, w, 16];
      if (!focus && placed.some(b => box[0] < b[0] + b[2] && box[0] + box[2] > b[0] && box[1] < b[1] + b[3] && box[1] + box[3] > b[1])) continue;
      placed.push(box);
      this.text(label, box[0] + 1, y, focus ? c.ink : c.label);
    }
  }

  drawApproaches(a) {
    const { ctx, c } = this;
    ctx.save();
    ctx.font = '600 10.5px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    for (const ap of a.apps || []) {
      const active = this.activeRunways.has(`${a.icao}|${ap.ident}`);
      const end = offset(ap.thr[0], ap.thr[1], ap.from, 10 * KM_PER_NM);
      const [x0, y0] = this.ll(ap.thr[0], ap.thr[1]), [x1, y1] = this.ll(end[0], end[1]);
      ctx.strokeStyle = active ? c.arr : c.ring; ctx.lineWidth = active ? 2 : 1.2; ctx.globalAlpha = active ? 0.9 : 0.8;
      ctx.setLineDash(active ? [] : [6, 4]);
      ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
      ctx.setLineDash([]);
      const len = Math.hypot(x1 - x0, y1 - y0);
      if (len > 60) {
        const nx = -(y1 - y0) / len, ny = (x1 - x0) / len;
        for (let nm = 1; nm <= 10; nm++) {
          const t = nm / 10, px = x0 + (x1 - x0) * t, py = y0 + (y1 - y0) * t, tk = nm % 5 === 0 ? 5 : 2.5;
          ctx.beginPath(); ctx.moveTo(px - nx * tk, py - ny * tk); ctx.lineTo(px + nx * tk, py + ny * tk); ctx.stroke();
        }
        ctx.globalAlpha = 1;
        this.text(ap.ident, x1 + (x1 - x0) / len * 10, y1 + (y1 - y0) / len * 10, active ? c.arr : c.label);
      }
    }
    ctx.restore();
  }

  polyline(pts) {
    if (!pts || pts.length < 2) return;
    const { ctx } = this;
    ctx.beginPath();
    pts.forEach((p, k) => { const [x, y] = this.ll(p[0], p[1]); k ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke();
  }

  seg(a, b) { const [x1, y1] = this.screen(...a), [x2, y2] = this.screen(...b); this.ctx.beginPath(); this.ctx.moveTo(x1, y1); this.ctx.lineTo(x2, y2); this.ctx.stroke(); }

  stadium(x, y, w, h, outline) {
    const { ctx } = this;
    const r = h / 2;
    ctx.beginPath();
    ctx.moveTo(x - w / 2 + r, y - r); ctx.lineTo(x + w / 2 - r, y - r); ctx.arc(x + w / 2 - r, y, r, -Math.PI / 2, Math.PI / 2);
    ctx.lineTo(x - w / 2 + r, y + r); ctx.arc(x - w / 2 + r, y, r, Math.PI / 2, Math.PI * 1.5); ctx.closePath();
    if (outline) ctx.stroke();
    ctx.fill();
  }

  hexagon(x, y, r) {
    const { ctx } = this;
    ctx.beginPath();
    for (let k = 0; k < 6; k++) { const a = Math.PI / 3 * k; const px = x + r * Math.cos(a), py = y + r * Math.sin(a); k ? ctx.lineTo(px, py) : ctx.moveTo(px, py); }
    ctx.closePath(); ctx.stroke();
    ctx.beginPath(); ctx.arc(x, y, 1.2, 0, Math.PI * 2); ctx.fill();
  }

  text(s, x, y, color) {
    const { ctx } = this;
    ctx.lineWidth = 3; ctx.strokeStyle = this.c.halo; ctx.lineJoin = 'round';
    ctx.strokeText(s, x, y);
    ctx.fillStyle = color; ctx.fillText(s, x, y);
  }

  path(h) {
    const { ctx } = this;
    if (!h.pts || h.pts.length < 2) return;
    ctx.save();
    ctx.lineJoin = 'round'; ctx.lineCap = 'round';
    ctx.lineWidth = h.width || 2.5; ctx.globalAlpha = h.alpha ?? 0.9;
    ctx.strokeStyle = h.color === 'hold' ? this.c.hold : h.color === 'ink' ? this.c.ink : (h.color || this.c.ink2);
    if (h.dash) ctx.setLineDash(h.dash);
    ctx.beginPath();
    h.pts.forEach((p, k) => { const [x, y] = this.ll(p[0], p[1]); k ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke();
    if (h.marker) {
      const p = h.marker; const [x, y] = this.ll(p[0], p[1]);
      ctx.setLineDash([]); ctx.globalAlpha = 1; ctx.fillStyle = ctx.strokeStyle;
      ctx.beginPath(); ctx.moveTo(x, y - 7); ctx.lineTo(x + 6, y + 5); ctx.lineTo(x - 6, y + 5); ctx.closePath(); ctx.fill();
    }
    ctx.restore();
  }
}
