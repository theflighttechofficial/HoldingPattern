// Canvas map of the Chennai terminal area: coastline, range rings, runways, trails and aircraft.
// No tiles and no network requests, so it works offline, on any static host and inside sandboxes.

const KM_PER_NM = 1.852;
const MIN_S = 0.35, MAX_S = 90;          // pixels per km
const PLANE = new Path2D('M0,-10 L1.5,-7.6 L1.5,-2.4 L9.4,2.6 L9.4,4.4 L1.5,2.2 L1.2,7 L3.8,8.9 L3.8,10.2 L0,9.2 L-3.8,10.2 L-3.8,8.9 L-1.2,7 L-1.5,2.2 L-9.4,4.4 L-9.4,2.6 L-1.5,-2.4 L-1.5,-7.6 Z');
const PH_VARS = ['--ph-other', '--s1', '--s3', '--s2', '--ph-ground'];

export class MapView {
  constructor(canvas, { lat, lon, runways = [], rings = [40, 100], iata = '' }) {
    this.cv = canvas;
    this.ctx = canvas.getContext('2d');
    this.lat0 = lat; this.lon0 = lon; this.iata = iata;
    this.kx = 111.32 * Math.cos(lat * Math.PI / 180);
    this.ky = 110.57;
    this.runways = runways.map(r => ({ name: r.name, a: this.proj(r.a[0], r.a[1]), b: this.proj(r.b[0], r.b[1]) }));
    this.rings = rings;
    this.refs = [];
    this.land = null;
    this.view = { cx: 0, cy: 0, s: 1 };
    this.w = 0; this.h = 0; this.dpr = 1;
    this.aircraft = []; this.trails = new Map(); this.highlights = [];
    this.selected = null; this.focusLabels = new Set();
    this.onSelect = () => {};
    this.pointers = new Map(); this.pinch = null; this.moved = 0; this.lastTap = 0;
    this.dirty = true; this.fitted = false;
    this.readColors();
    this.bind();
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    this.resize();
  }

  proj(lat, lon) { return [(lon - this.lon0) * this.kx, -(lat - this.lat0) * this.ky]; }
  screen(x, y) { return [this.w / 2 + (x - this.view.cx) * this.view.s, this.h / 2 + (y - this.view.cy) * this.view.s]; }
  km(X, Y) { return [this.view.cx + (X - this.w / 2) / this.view.s, this.view.cy + (Y - this.h / 2) / this.view.s]; }

  readColors() {
    const cs = getComputedStyle(document.documentElement);
    const g = v => cs.getPropertyValue(v).trim();
    this.c = { sea: g('--map-sea'), land: g('--map-land'), coast: g('--map-coast'), ring: g('--map-ring'), label: g('--map-label'),
      halo: g('--map-halo'), ink: g('--ink'), ink2: g('--ink-2'), surface: g('--surface'), edge: g('--icon-edge'),
      hold: g('--s2'), crit: g('--crit'), ph: PH_VARS.map(g) };
    this.dirty = true;
  }

  setBasemap(bm) {
    const p = new Path2D();
    for (const poly of bm.land || []) {
      poly.forEach(([lon, lat], i) => { const [x, y] = this.proj(lat, lon); i ? p.lineTo(x, y) : p.moveTo(x, y); });
      p.closePath();
    }
    this.land = p;
    this.refs = (bm.airports || []).map(a => ({ iata: a.iata, xy: this.proj(a.lat, a.lon) }));
    this.dirty = true;
  }

  resize() {
    const r = this.cv.parentElement.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.w = r.width; this.h = r.height;
    this.cv.width = Math.round(r.width * this.dpr); this.cv.height = Math.round(r.height * this.dpr);
    if (!this.fitted) { this.fit(); this.fitted = true; }
    this.dirty = true;
  }

  fit(nm) {
    const r = (nm || (this.w < 600 ? 62 : 104)) * KM_PER_NM;
    this.view = { cx: 0, cy: 0, s: Math.max(MIN_S, Math.min(MAX_S, Math.min(this.w, this.h) / (2 * r))) };
    this.dirty = true;
  }

  zoomAt(X, Y, f) {
    const [x, y] = this.km(X, Y);
    const s = Math.max(MIN_S, Math.min(MAX_S, this.view.s * f));
    this.view = { s, cx: x - (X - this.w / 2) / s, cy: y - (Y - this.h / 2) / s };
    this.clampView();
    this.dirty = true;
  }

  zoomBy(f) { this.zoomAt(this.w / 2, this.h / 2, f); }

  centerOn(lat, lon, minScale) {
    const [x, y] = this.proj(lat, lon);
    this.view.cx = x; this.view.cy = y;
    if (minScale && this.view.s < minScale) this.view.s = minScale;
    this.clampView();
    this.dirty = true;
  }

  clampView() {
    const lim = 420;   // km from the airport
    this.view.cx = Math.max(-lim, Math.min(lim, this.view.cx));
    this.view.cy = Math.max(-lim, Math.min(lim, this.view.cy));
  }

  bind() {
    const cv = this.cv;
    const pos = e => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    cv.addEventListener('pointerdown', e => {
      cv.setPointerCapture(e.pointerId);
      const [x, y] = pos(e);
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
      if (k) { this.view.cx += k[0] / this.view.s; this.view.cy += k[1] / this.view.s; this.dirty = true; e.preventDefault(); }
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
      const [x, y] = this.screen(...this.proj(a.lat, a.lon));
      const d = (x - X) ** 2 + (y - Y) ** 2;
      if (d < bd) { bd = d; best = a; }
    }
    this.onSelect(best ? best.i : null);
  }

  setFrame(aircraft, trails, highlights) {
    this.aircraft = aircraft;
    this.trails = trails || new Map();
    this.highlights = highlights || [];
    this.dirty = true;
  }

  draw() {
    if (!this.dirty || this.w < 2) return;
    this.dirty = false;
    const { ctx, c, dpr, view } = this;
    const S = view.s;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = c.sea; ctx.fillRect(0, 0, this.w, this.h);
    // land in km space
    if (this.land) {
      ctx.save();
      ctx.setTransform(dpr * S, 0, 0, dpr * S, dpr * (this.w / 2 - view.cx * S), dpr * (this.h / 2 - view.cy * S));
      ctx.fillStyle = c.land; ctx.fill(this.land);
      ctx.lineWidth = 1 / S; ctx.strokeStyle = c.coast; ctx.stroke(this.land);
      ctx.restore();
    }
    const [ax, ay] = this.screen(0, 0);
    // range rings
    ctx.font = '11px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
    for (const nm of this.rings) {
      const r = nm * KM_PER_NM * S;
      ctx.setLineDash([4, 5]); ctx.lineWidth = 1; ctx.strokeStyle = c.ring;
      ctx.beginPath(); ctx.arc(ax, ay, r, 0, Math.PI * 2); ctx.stroke();
      ctx.setLineDash([]);
      if (r > 30) this.text(`${nm} NM`, ax, ay - r - 3, c.label);
    }
    ctx.setLineDash([]);
    // reference airports
    ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
    for (const r of this.refs) {
      const [x, y] = this.screen(...r.xy);
      if (x < -20 || y < -20 || x > this.w + 20 || y > this.h + 20) continue;
      ctx.fillStyle = c.label; ctx.fillRect(x - 2.5, y - 2.5, 5, 5);
      this.text(r.iata, x + 6, y, c.label);
    }
    // highlighted paths (holds, diversions, the selected flight)
    for (const h of this.highlights) this.path(h);
    // trails
    ctx.lineJoin = 'round'; ctx.lineCap = 'round';
    for (const [icao, pts] of this.trails) {
      if (pts.length < 2) continue;
      const sel = icao === this.selected;
      ctx.lineWidth = sel ? 2.4 : 1.5;
      ctx.globalAlpha = sel ? 0.95 : 0.55;
      let run = null;
      for (let k = 0; k < pts.length; k++) {
        const p = pts[k];
        const [x, y] = this.screen(...this.proj(p[0], p[1]));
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
    // runways and the airport label
    ctx.strokeStyle = c.ink; ctx.lineWidth = Math.max(2.5, Math.min(7, 0.06 * S * 1.2));
    for (const r of this.runways) {
      const [x1, y1] = this.screen(...r.a), [x2, y2] = this.screen(...r.b);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    }
    ctx.font = '600 12px system-ui, -apple-system, sans-serif'; ctx.textAlign = 'left';
    this.text(this.iata, ax + 9, ay + 13, c.ink);
    // aircraft
    const size = Math.max(13, Math.min(20, 9 + S * 0.9));
    const placed = [];
    const labelled = [];
    for (const a of this.aircraft) {
      const [x, y] = this.screen(...this.proj(a.lat, a.lon));
      if (x < -30 || y < -30 || x > this.w + 30 || y > this.h + 30) continue;
      const col = c.ph[a.ph] || c.ph[0];
      if (a.ph === 4) {
        ctx.fillStyle = col; ctx.beginPath(); ctx.arc(x, y, S > 6 ? 3.2 : 2.2, 0, Math.PI * 2); ctx.fill();
      } else {
        ctx.save(); ctx.translate(x, y); ctx.rotate(((a.trk ?? 0) * Math.PI) / 180);
        const k = size / 20; ctx.scale(k, k);
        ctx.lineWidth = 1.6 / k; ctx.strokeStyle = c.edge; ctx.stroke(PLANE);
        ctx.fillStyle = col; ctx.fill(PLANE);
        ctx.restore();
      }
      if (a.i === this.selected) {
        ctx.strokeStyle = c.ink; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, size * 0.8, 0, Math.PI * 2); ctx.stroke();
      }
      const wants = a.i === this.selected || a.ph === 3 || this.focusLabels.has(a.c) || (S > 1.6 && a.ph !== 4) || (S > 7);
      if (wants && a.c) labelled.push({ a, x, y, pri: a.i === this.selected ? 0 : this.focusLabels.has(a.c) ? 1 : a.ph === 3 ? 2 : 3 });
    }
    labelled.sort((p, q) => p.pri - q.pri);
    ctx.font = '600 11.5px system-ui, -apple-system, sans-serif'; ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
    for (const { a, x, y, pri } of labelled) {
      const alt = a.ph === 4 ? 'gnd' : a.alt == null ? '' : a.alt >= 10000 ? `FL${String(Math.round(a.alt / 100)).padStart(3, '0')}` : `${Math.round(a.alt / 100) * 100} ft`;
      const label = alt ? `${a.c}  ${alt}` : a.c;
      const w = ctx.measureText(label).width + 6;
      const box = [x + size * 0.6, y - 8, w, 16];
      if (pri > 1 && placed.some(b => box[0] < b[0] + b[2] && box[0] + box[2] > b[0] && box[1] < b[1] + b[3] && box[1] + box[3] > b[1])) continue;
      placed.push(box);
      this.text(label, box[0] + 3, y, pri === 0 ? c.ink : c.label);
    }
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
    h.pts.forEach((p, k) => { const [x, y] = this.screen(...this.proj(p[0], p[1])); k ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke();
    if (h.marker) {
      const p = h.marker; const [x, y] = this.screen(...this.proj(p[0], p[1]));
      ctx.setLineDash([]); ctx.globalAlpha = 1; ctx.fillStyle = ctx.strokeStyle;
      ctx.beginPath(); ctx.moveTo(x, y - 7); ctx.lineTo(x + 6, y + 5); ctx.lineTo(x - 6, y + 5); ctx.closePath(); ctx.fill();
    }
    ctx.restore();
  }
}
