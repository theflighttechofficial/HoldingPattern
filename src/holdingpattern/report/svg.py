"""Tiny server-side SVG chart kit for the report.

Charts render to static SVG (readable without JavaScript); each mark is a focusable
group carrying ``data-v`` (value) and ``data-l`` (label) that the page's small script
turns into a tooltip. Colours are CSS classes bound to custom properties, so light and
dark themes swap in one place. Specs follow the dataviz rules: <=24px bars with 4px
rounded data-ends, 2px lines, >=8px markers with a 2px surface ring, hairline grid.
"""

from __future__ import annotations

import math
from html import escape

FONT = 12


def _a(v) -> str:
    return escape(str(v), quote=True)


def nice_step(raw: float) -> float:
    if raw <= 0:
        return 1.0
    exp = math.floor(math.log10(raw))
    f = raw / 10 ** exp
    nf = 1 if f <= 1 else 2 if f <= 2 else 2.5 if f <= 2.5 else 5 if f <= 5 else 10
    return nf * 10 ** exp


def nice_ticks(vmin: float, vmax: float, n: int = 4) -> list[float]:
    vmin, vmax = min(0.0, vmin), max(vmax, 1e-9)
    step = nice_step((vmax - vmin) / n)
    lo = math.floor(vmin / step) * step
    hi = math.ceil(vmax / step) * step
    count = int(round((hi - lo) / step))
    return [lo + i * step for i in range(count + 1)]


def tick_label(v: float, step: float) -> str:
    if abs(v) >= 10_000:
        return f"{v / 1000:.0f}K"
    if step >= 1:
        return f"{v:,.0f}"
    return f"{v:.1f}"


def _bar_path(x: float, y_top: float, w: float, y_base: float, r: float = 4.0) -> str:
    """Column with a rounded data-end (top) and a square baseline end."""
    h = y_base - y_top
    if h <= 0:
        return ""
    r = min(r, w / 2, h)
    return (f"M{x:.1f},{y_base:.1f}L{x:.1f},{y_top + r:.1f}Q{x:.1f},{y_top:.1f} {x + r:.1f},{y_top:.1f}"
            f"L{x + w - r:.1f},{y_top:.1f}Q{x + w:.1f},{y_top:.1f} {x + w:.1f},{y_top + r:.1f}L{x + w:.1f},{y_base:.1f}Z")


def _bar_path_down(x: float, y_base: float, w: float, y_bottom: float, r: float = 4.0) -> str:
    """Negative column: square at the zero line, rounded data-end at the bottom."""
    h = y_bottom - y_base
    if h <= 0:
        return ""
    r = min(r, w / 2, h)
    return (f"M{x:.1f},{y_base:.1f}L{x + w:.1f},{y_base:.1f}L{x + w:.1f},{y_bottom - r:.1f}"
            f"Q{x + w:.1f},{y_bottom:.1f} {x + w - r:.1f},{y_bottom:.1f}L{x + r:.1f},{y_bottom:.1f}"
            f"Q{x:.1f},{y_bottom:.1f} {x:.1f},{y_bottom - r:.1f}Z")


def _hbar_path(x_base: float, y: float, x_end: float, h: float, r: float = 4.0) -> str:
    w = x_end - x_base
    if w <= 0:
        return ""
    r = min(r, h / 2, w)
    return (f"M{x_base:.1f},{y:.1f}L{x_end - r:.1f},{y:.1f}Q{x_end:.1f},{y:.1f} {x_end:.1f},{y + r:.1f}"
            f"L{x_end:.1f},{y + h - r:.1f}Q{x_end:.1f},{y + h:.1f} {x_end - r:.1f},{y + h:.1f}L{x_base:.1f},{y + h:.1f}Z")


def column_chart(labels: list[str], values: list[float], tips: list[str], *, width: int = 440, height: int = 220,
                 x_every: int = 1, value_fmt=lambda v: f"{v:.0f}", series_class: str = "s1",
                 emphasis: set[int] | None = None, aria: str = "") -> str:
    ml, mr, mt, mb = 40, 8, 10, 26
    pw, ph = width - ml - mr, height - mt - mb
    clean = [0.0 if (v is None or (isinstance(v, float) and math.isnan(v))) else float(v) for v in values]
    ticks = nice_ticks(min(clean + [0.0]), max(clean + [0.0]))
    lo, hi = ticks[0], ticks[-1]
    step = ticks[1] - ticks[0] if len(ticks) > 1 else 1

    def y(v):
        return mt + ph - (v - lo) / (hi - lo) * ph

    n = max(len(clean), 1)
    band = pw / n
    bw = min(24.0, band * 0.62)
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{_a(aria)}">']
    for t in ticks:
        cls = "axis" if t == 0 else "grid"
        out.append(f'<line class="{cls}" x1="{ml}" x2="{width - mr}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>')
        out.append(f'<text class="tick" x="{ml - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{tick_label(t, step)}</text>')
    for i, (lab, v, tip) in enumerate(zip(labels, clean, tips)):
        x0 = ml + i * band
        cls = series_class if emphasis is None or i in emphasis else "muted"
        bx = x0 + (band - bw) / 2
        path = _bar_path(bx, y(v), bw, y(0)) if v >= 0 else _bar_path_down(bx, y(0), bw, y(v))
        out.append(f'<g class="mark" tabindex="0" data-v="{_a(value_fmt(v))}" data-l="{_a(tip)}">'
                   f'<rect class="hit" x="{x0:.1f}" y="{mt}" width="{band:.1f}" height="{ph}"/>'
                   f'<path class="bar {cls}" d="{path}"/></g>')
        if i % x_every == 0:
            out.append(f'<text class="tick" x="{x0 + band / 2:.1f}" y="{height - 8}" text-anchor="middle">{_a(lab)}</text>')
    out.append("</svg>")
    return "".join(out)


def line_chart(labels: list[str], values: list[float | None], tips: list[str], *, width: int = 440, height: int = 220,
               x_every: int = 1, value_fmt=lambda v: f"{v:.1f}", end_label: str | None = None, aria: str = "") -> str:
    ml, mr, mt, mb = 40, 46, 10, 26
    pw, ph = width - ml - mr, height - mt - mb
    vals = [None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v) for v in values]
    present = [v for v in vals if v is not None] or [0.0]
    ticks = nice_ticks(min(present + [0.0]), max(present))
    lo, hi = ticks[0], ticks[-1]
    step = ticks[1] - ticks[0] if len(ticks) > 1 else 1
    n = max(len(vals), 1)
    band = pw / n

    def x(i):
        return ml + band * (i + 0.5)

    def y(v):
        return mt + ph - (v - lo) / (hi - lo) * ph

    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{_a(aria)}">']
    for t in ticks:
        cls = "axis" if t == 0 else "grid"
        out.append(f'<line class="{cls}" x1="{ml}" x2="{width - mr}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>')
        out.append(f'<text class="tick" x="{ml - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{tick_label(t, step)}</text>')
    segs, cur = [], []
    for i, v in enumerate(vals):
        if v is None:
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(f"{x(i):.1f},{y(v):.1f}")
    if cur:
        segs.append(cur)
    for s in segs:
        out.append(f'<polyline class="line s1" points="{" ".join(s)}"/>')
    out.append(f'<line class="xhair" x1="0" x2="0" y1="{mt}" y2="{mt + ph}"/>')
    for i, (lab, v, tip) in enumerate(zip(labels, vals, tips)):
        if v is not None:
            out.append(f'<g class="mark" tabindex="0" data-x="{x(i):.1f}" data-v="{_a(value_fmt(v))}" data-l="{_a(tip)}">'
                       f'<rect class="hit" x="{ml + i * band:.1f}" y="{mt}" width="{band:.1f}" height="{ph}"/>'
                       f'<circle class="dot s1" cx="{x(i):.1f}" cy="{y(v):.1f}" r="4"/></g>')
        if i % x_every == 0:
            out.append(f'<text class="tick" x="{x(i):.1f}" y="{height - 8}" text-anchor="middle">{_a(lab)}</text>')
    last = max((i for i, v in enumerate(vals) if v is not None), default=None)
    if last is not None:
        out.append(f'<circle class="dot s1 static" cx="{x(last):.1f}" cy="{y(vals[last]):.1f}" r="4"/>')
        out.append(f'<text class="vlabel" x="{x(last) + 8:.1f}" y="{y(vals[last]) + 4:.1f}">'
                   f'{_a(end_label or value_fmt(vals[last]))}</text>')
    out.append("</svg>")
    return "".join(out)


def hbar_chart(labels: list[str], values: list[float], tips: list[str], *, width: int = 440, row: int = 28,
               value_fmt=lambda v: f"{v:.0f}", emphasis: set[int] | None = None, label_w: int = 132, aria: str = "") -> str:
    mt, mb, mr = 6, 6, 56
    height = mt + mb + row * max(len(values), 1)
    vmax = max([float(v) for v in values] + [1e-9])
    pw = width - label_w - mr
    bh = min(18.0, row * 0.6)
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{_a(aria)}">']
    out.append(f'<line class="axis" x1="{label_w}" x2="{label_w}" y1="{mt}" y2="{height - mb}"/>')
    for i, (lab, v, tip) in enumerate(zip(labels, values, tips)):
        y0 = mt + i * row
        x_end = label_w + float(v) / vmax * pw
        cls = "s1" if emphasis is None or i in emphasis else "muted"
        out.append(f'<g class="mark" tabindex="0" data-v="{_a(value_fmt(v))}" data-l="{_a(tip)}">'
                   f'<rect class="hit" x="0" y="{y0:.1f}" width="{width}" height="{row}"/>'
                   f'<path class="bar {cls}" d="{_hbar_path(label_w, y0 + (row - bh) / 2, x_end, bh)}"/></g>')
        out.append(f'<text class="cat" x="{label_w - 8}" y="{y0 + row / 2 + 4:.1f}" text-anchor="end">{_a(lab)}</text>')
        out.append(f'<text class="vlabel" x="{x_end + 6:.1f}" y="{y0 + row / 2 + 4:.1f}">{_a(value_fmt(v))}</text>')
    out.append("</svg>")
    return "".join(out)


# --------------------------------------------------------------------------- map

class Projection:
    def __init__(self, lat0: float, lon0: float, radius_nm: float, width: int, height: int):
        self.lat0, self.lon0, self.w, self.h = lat0, lon0, width, height
        self.k = (height / 2 - 18) / (radius_nm / 60.0)  # px per degree latitude
        self.c = math.cos(math.radians(lat0))

    def __call__(self, lat: float, lon: float) -> tuple[float, float]:
        return self.w / 2 + (lon - self.lon0) * self.c * self.k, self.h / 2 - (lat - self.lat0) * self.k

    def nm(self, nm: float) -> float:
        return nm / 60.0 * self.k


def _poly(points, proj: Projection) -> str:
    return " ".join("%.1f,%.1f" % proj(la, lo) for la, lo in points)


def map_chart(basemap: dict, airport, holds: list[dict], go_arounds: list[dict], diversions: list[dict],
              *, rings_nm=(40, 100), radius_nm: float = 112, width: int = 1000, height: int = 620, aria: str = "",
              ui: float = 1.0, clip_id: str = "mapclip") -> str:
    """``ui`` scales text, strokes and markers so a narrow (mobile) variant stays legible."""
    proj = Projection(airport.lat, airport.lon, radius_nm, width, height)
    fs, fs_apt = 11 * ui, 12 * ui
    trk_w, hit_w = 2 * ui, 14 * ui
    out = [f'<svg class="chart map" viewBox="0 0 {width} {height}" role="img" aria-label="{_a(aria)}">',
           f'<defs><clipPath id="{clip_id}"><rect x="0" y="0" width="{width}" height="{height}" rx="8"/></clipPath></defs>',
           f'<g clip-path="url(#{clip_id})">', f'<rect class="sea" x="0" y="0" width="{width}" height="{height}"/>']
    for ring in basemap.get("land", []):
        pts = " ".join("%.1f,%.1f" % proj(la, lo) for lo, la in ring)
        out.append(f'<polygon class="land" points="{pts}"/>')
    cx, cy = proj(airport.lat, airport.lon)
    for r in rings_nm:
        out.append(f'<circle class="ring" cx="{cx:.1f}" cy="{cy:.1f}" r="{proj.nm(r):.1f}"/>')
        out.append(f'<text class="ringlabel" style="font-size:{fs:.0f}px" x="{cx:.1f}" y="{cy - proj.nm(r) - 5 * ui:.1f}" text-anchor="middle">{r} NM</text>')
    for ref in basemap.get("airports", []):
        x, y = proj(ref["lat"], ref["lon"])
        if 10 < x < width - 10 and 10 < y < height - 10:
            out.append(f'<circle class="refapt" cx="{x:.1f}" cy="{y:.1f}" r="{3 * ui:.1f}"/>'
                       f'<text class="reflabel" style="font-size:{fs:.0f}px" x="{x + 6 * ui:.1f}" y="{y + 4 * ui:.1f}">{_a(ref["iata"])}</text>')
    for d in diversions:
        pts = _poly([(p[0], p[1]) for p in d["path"]], proj)
        out.append(f'<g class="mark" tabindex="0" data-v="{_a(d["v"])}" data-l="{_a(d["l"])}">'
                   f'<polyline class="hitline" style="stroke-width:{hit_w:.0f}" points="{pts}"/>'
                   f'<polyline class="trk s3" style="stroke-width:{trk_w:.1f}" points="{pts}"/></g>')
    for h in holds:
        pts = _poly([(p[0], p[1]) for p in h["path"]], proj)
        out.append(f'<g class="mark" tabindex="0" data-v="{_a(h["v"])}" data-l="{_a(h["l"])}">'
                   f'<polyline class="hitline" style="stroke-width:{hit_w:.0f}" points="{pts}"/>'
                   f'<polyline class="trk s1" style="stroke-width:{trk_w:.1f}" points="{pts}"/></g>')
    for rw in airport.runways:
        if rw.ident > rw.opposite:
            continue
        opp = next(o for o in airport.runways if o.ident == rw.opposite)
        x1, y1 = proj(rw.lat, rw.lon)
        x2, y2 = proj(opp.lat, opp.lon)
        out.append(f'<line class="runway" style="stroke-width:{3 * ui:.1f}" x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}"/>')
    for g in go_arounds:
        x, y = proj(g["lat"], g["lon"])
        out.append(f'<g class="mark" tabindex="0" data-v="{_a(g["v"])}" data-l="{_a(g["l"])}">'
                   f'<circle class="hit" cx="{x:.1f}" cy="{y:.1f}" r="{12 * ui:.0f}"/>'
                   f'<circle class="dot s2" style="stroke-width:{2 * ui:.1f}" cx="{x:.1f}" cy="{y:.1f}" r="{5 * ui:.1f}"/></g>')
    out.append(f'<text class="aptlabel" style="font-size:{fs_apt:.0f}px" x="{cx + 10 * ui:.1f}" y="{cy + 22 * ui:.1f}">{_a(airport.iata)}</text>')
    bar = proj.nm(20)
    out.append(f'<line class="scale" style="stroke-width:{2 * ui:.1f}" x1="20" x2="{20 + bar:.1f}" y1="{height - 22 * ui}" y2="{height - 22 * ui}"/>'
               f'<text class="ringlabel" style="font-size:{fs:.0f}px" x="20" y="{height - 30 * ui}">20 NM</text>')
    out.append(f'<text class="ringlabel" style="font-size:{fs:.0f}px" x="{width - 20}" y="{28 * ui}" text-anchor="end">N ↑</text>')
    out.append("</g></svg>")
    return "".join(out)
