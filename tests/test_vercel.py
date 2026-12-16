"""Vercel pieces: the build script and the /api/live function (needs Node.js; skipped without it)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js not installed")


def test_vercel_config_matches_repository():
    cfg = json.loads((ROOT / "vercel.json").read_text())
    assert cfg["framework"] is None and cfg["outputDirectory"] == "dist"
    assert (ROOT / cfg["buildCommand"].split()[-1]).exists()
    for fn in cfg["functions"]:
        assert (ROOT / fn).exists()
    ignored = (ROOT / ".vercelignore").read_text().split()
    assert "/pyproject.toml" in ignored and "/src" in ignored and "/site" not in ignored


def test_build_script_publishes_site_with_connect_button(tmp_path):
    work = tmp_path / "repo"
    (work / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "vercel-build.mjs", work / "scripts")
    shutil.copytree(ROOT / "site", work / "site", ignore=shutil.ignore_patterns("days", "live", "replays"))
    out = subprocess.run([NODE, "scripts/vercel-build.mjs"], cwd=work, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    site = json.loads((work / "dist" / "data" / "site.json").read_text())
    assert site["live_api"] == "api/live" and site["mode"] == "static"
    assert (work / "dist" / "js" / "engine.js").exists()

    (work / "site" / "js" / "engine.js").unlink()          # a broken site/ must fail the build
    bad = subprocess.run([NODE, "scripts/vercel-build.mjs"], cwd=work, capture_output=True, text=True, timeout=60)
    assert bad.returncode == 1 and "engine.js" in bad.stderr


HARNESS = r"""
const handler = require(process.argv[2]);
const mk = () => { const r = { headers: {} }; r.setHeader = (k, v) => { r.headers[k] = v; };
  r.status = c => { r.code = c; return r; }; r.json = b => { r.body = b; return r; }; return r; };
(async () => {
  const out = {};
  global.fetch = async () => ({ ok: true, json: async () => ({ now: 1796200000123, ac: [
    { hex: '801411', flight: 'IGO2002 ', lat: 12.9, lon: 79.5, alt_baro: 11000, gs: 231, track: 250, baro_rate: 0, t: 'A21N', seen_pos: 1 },
    { hex: 'abc123', flight: 'VIP1', lat: 13, lon: 80, alt_baro: 5000 },
    { hex: 'f00001', flight: 'IAF123', lat: 13, lon: 80, alt_baro: 5000, dbFlags: 1 },
    { hex: '8006f1', flight: 'AIC560', lat: 12.99, lon: 80.17, alt_baro: 'ground', gs: 12, track: 70 },
    { hex: 'f00002', lat: 13, lon: 80, alt_baro: 9000 } ] }) });
  let r = mk(); await handler({}, r); out.ok = { code: r.code, cache: r.headers['Cache-Control'], body: r.body };
  global.fetch = async url => url.includes('adsb.lol') ? { ok: false, status: 429 } : { ok: true, json: async () => ({ now: 1, ac: [] }) };
  r = mk(); await handler({}, r); out.fallback = { code: r.code, source: r.body.source };
  global.fetch = async () => { throw new Error('down'); };
  r = mk(); await handler({}, r); out.down = { code: r.code, body: r.body };
  console.log(JSON.stringify(out));
})();
"""


def test_live_function_filters_and_falls_back(tmp_path):
    script = tmp_path / "harness.cjs"
    script.write_text(HARNESS)
    run = subprocess.run([NODE, str(script), str(ROOT / "api" / "live.js")], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out["ok"]["code"] == 200 and "s-maxage=4" in out["ok"]["cache"]
    ac = out["ok"]["body"]["ac"]
    assert [a[1] for a in ac] == ["IGO2002", "AIC560"]               # VIP, military and no-callsign dropped
    assert ac[1][5] is None and ac[1][6] == 1                         # on the ground
    assert out["ok"]["body"]["now"] == pytest.approx(1796200000.123)
    assert out["fallback"] == {"code": 200, "source": "airplaneslive"}
    assert out["down"]["code"] == 502 and len(out["down"]["body"]["details"]) == 2


ENGINE = r"""
import { readFileSync } from 'node:fs';
const { LiveEngine } = await import(process.argv[2]);
const snaps = JSON.parse(readFileSync(process.argv[3], 'utf8'));
const eng = new LiveEngine({ lat: 12.990005, lon: 80.169296, elevation_ft: 52, iata: 'MAA' },
  [{ ident: '07', heading: 71 }, { ident: '25', heading: 251 }, { ident: '12', heading: 119 }, { ident: '30', heading: 299 }]);
const feed = []; let holdingSeen = false, lastTick = null;
for (const s of snaps) {
  const out = eng.ingest(s);
  feed.push(...out.feed.map(f => ({ kind: f.kind, rw: f.rw ?? null, laps: f.laps ?? null })));
  if (out.tick.ac.some(r => r[8] === 3)) holdingSeen = true;
  lastTick = out.tick;
}
console.log(JSON.stringify({ feed, holdingSeen, state: lastTick.state }));
"""


def test_browser_engine_detects_hold_and_landing(cfg, tmp_path):
    """The in-browser detectors (site/js/engine.js) on the synthetic arrival used by the Python tests."""
    from test_pipeline import arrival_with_hold

    pos = arrival_with_hold(cfg, t0=1_794_200_000.0).sort_values("ts")
    snaps, t = [], float(pos["ts"].min())
    end = float(pos["ts"].max()) + 400
    while t <= end:                                     # what /api/live would return every 5 seconds
        w = pos[(pos["ts"] <= t) & (pos["ts"] > t - 60)]
        ac = []
        if len(w):
            r = w.iloc[-1]
            ground = bool(r["on_ground"])
            ac.append([r["icao"], r["callsign"], "A320", float(r["lat"]), float(r["lon"]),
                       None if ground else float(r["alt_baro"]), int(ground), float(r["gs"]), float(r["track"]),
                       None, None, round(t - float(r["ts"]), 1)])
        snaps.append({"now": t, "source": "test", "ac": ac})
        t += 5
    (tmp_path / "snaps.json").write_text(json.dumps(snaps))
    (tmp_path / "run.mjs").write_text(ENGINE)
    engine = (ROOT / "site" / "js" / "engine.js").as_uri()
    run = subprocess.run([NODE, str(tmp_path / "run.mjs"), engine, str(tmp_path / "snaps.json")],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    kinds = [f["kind"] for f in out["feed"]]
    assert "hold_start" in kinds and "hold" in kinds and out["holdingSeen"]
    assert {"kind": "landing", "rw": "07", "laps": None} in out["feed"]
    assert "go_around" not in kinds
    hold = next(f for f in out["feed"] if f["kind"] == "hold")
    assert hold["laps"] >= 1
    assert out["state"]["arrivals_60m"] == 1


AREAS = r"""
const live = require(process.argv[2]);
const mk = () => { const r = { headers: {} }; r.setHeader = (k, v) => { r.headers[k] = v; };
  r.status = c => { r.code = c; return r; }; r.json = b => { r.body = b; return r; }; return r; };
(async () => {
  const urls = [];
  global.fetch = async url => { urls.push(url); return { ok: true, json: async () => ({ now: 1796200000, ac: [] }) }; };
  const out = { tiles: live.TILES.length, areas: {
    tile: live.area({ tile: '3' }), bad: live.area({ tile: '99' }),
    point: live.area({ lat: '13.03', lon: '77.61', r: '500' }), dflt: live.area({}) } };
  let r = mk(); await live({ query: { tile: '3' } }, r); out.tileRes = { code: r.code, cache: r.headers['Cache-Control'], tile: r.body.tile, n: r.body.tiles };
  r = mk(); await live({ query: { tile: 'x' } }, r); out.badRes = r.code;
  r = mk(); await live({ query: { lat: '28.56', lon: '77.1' } }, r); out.pointRes = { code: r.code, r: r.body.r, center: r.body.center };
  out.urls = urls;
  console.log(JSON.stringify(out));
})();
"""


def test_live_function_tiles_and_points(tmp_path):
    """India sweep tiles and focus-point requests: validated, rounded for the CDN cache, cached longer for tiles."""
    script = tmp_path / "areas.cjs"
    script.write_text(AREAS)
    run = subprocess.run([NODE, str(script), str(ROOT / "api" / "live.js")], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    a = out["areas"]
    assert a["tile"]["r"] == 250 and a["tile"]["tile"] == 3 and "error" in a["bad"]
    assert a["point"] == {"lat": 13.0, "lon": 77.5, "r": 250, "maxAge": 4}
    assert a["dflt"]["r"] == 130
    assert out["tileRes"] == {"code": 200, "cache": "public, max-age=0, s-maxage=20, stale-while-revalidate=20", "tile": 3, "n": out["tiles"]}
    assert out["badRes"] == 400
    assert out["pointRes"]["r"] == 130 and out["pointRes"]["center"] == [28.5, 77.0]
    assert out["urls"][1].endswith("/v2/point/28.5/77/130")


ENGINE_MULTI = r"""
import { readFileSync } from 'node:fs';
const { LiveEngine, runwayHeadings } = await import(process.argv[2]);
const { mergeSnapshot } = await import(process.argv[3]);
const snaps = JSON.parse(readFileSync(process.argv[4], 'utf8'));
const airports = JSON.parse(readFileSync(process.argv[5], 'utf8')).airports.filter(a => ['VOMM', 'VOBL', 'VOTP', 'VOPC'].includes(a.icao));
const home = airports.find(a => a.icao === 'VOMM');
const eng = new LiveEngine(home, runwayHeadings(home.runways), { airports });
const feed = []; let tick = null;
for (const s of snaps) { const out = eng.ingest(s); feed.push(...out.feed); tick = out.tick; }
const snap = eng.snapshot(snaps[snaps.length - 1].now);
const merged = mergeSnapshot(mergeSnapshot(null, snap), snap);
console.log(JSON.stringify({
  kinds: feed.map(f => [f.kind, f.apt ?? null]), airports: Object.keys(snap.airports),
  holds: snap.airports.VOMM?.holds.length, routes: snap.airports.VOMM?.routes.length, route: snap.airports.VOMM?.routes[0],
  mergedHolds: merged.airports.VOMM.holds.length, state: tick.state, perAirport: tick.airports,
}));
"""


def test_browser_engine_attributes_to_nearest_airport(cfg, tmp_path):
    """The India explorer: with a list of airports, events go to the nearest one and snapshot() feeds the static store."""
    from test_pipeline import arrival_with_hold

    pos = arrival_with_hold(cfg, t0=1_794_200_000.0).sort_values("ts")
    snaps, t = [], float(pos["ts"].min())
    while t <= float(pos["ts"].max()) + 400:
        w = pos[(pos["ts"] <= t) & (pos["ts"] > t - 60)]
        ac = []
        if len(w):
            r = w.iloc[-1]
            ground = bool(r["on_ground"])
            ac.append([r["icao"], r["callsign"], "A20N", float(r["lat"]), float(r["lon"]),
                       None if ground else float(r["alt_baro"]), int(ground), float(r["gs"]), float(r["track"]),
                       None, None, round(t - float(r["ts"]), 1)])
        snaps.append({"now": t, "source": "test", "ac": ac})
        t += 5
    (tmp_path / "snaps.json").write_text(json.dumps(snaps))
    (tmp_path / "run.mjs").write_text(ENGINE_MULTI)
    js = ROOT / "src" / "holdingpattern" / "web" / "static"
    run = subprocess.run([NODE, str(tmp_path / "run.mjs"), (js / "js" / "engine.js").as_uri(), (js / "js" / "store.js").as_uri(),
                          str(tmp_path / "snaps.json"), str(js / "data" / "india" / "airports.json")],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    kinds = [tuple(k) for k in out["kinds"]]
    assert ("hold_start", "VOMM") in kinds and ("hold", "VOMM") in kinds and ("landing", "VOMM") in kinds
    assert "VOMM" in out["airports"] and out["holds"] == 1 and out["mergedHolds"] == 1   # merging twice keeps one
    assert out["routes"] == 1 and out["route"]["rw"] == "07" and len(out["route"]["pts"]) >= 4
    assert out["state"]["arrivals_60m"] == 1 and out["perAirport"]["VOMM"]["l60"] == 1


METAR_HARNESS = r"""
const handler = require(process.argv[2]);
const mk = () => { const r = { headers: {} }; r.setHeader = (k, v) => { r.headers[k] = v; };
  r.status = c => { r.code = c; return r; }; r.json = b => { r.body = b; return r; }; return r; };
(async () => {
  const out = {};
  let asked = null;
  global.fetch = async url => { asked = url; return { ok: true, text: async () => JSON.stringify([
    { obsTime: 1797300600, rawOb: 'METAR VOMM 151030Z 25010KT 6000 NSC 31/22 Q1010 NOSIG' },
    { obsTime: 1797298800, rawOb: 'METAR VOMM 151000Z 24008KT 6000 NSC 31/22 Q1010 NOSIG' },
    { obsTime: 'x', rawOb: 'broken' } ]) }; };
  let r = mk(); await handler({}, r); out.ok = { code: r.code, cache: r.headers['Cache-Control'], body: r.body, asked };
  global.fetch = async () => { throw new Error('down'); };
  r = mk(); await handler({}, r); out.down = { code: r.code, cache: r.headers['Cache-Control'] };
  console.log(JSON.stringify(out));
})();
"""


def test_metar_function_returns_sorted_reports_and_caches(tmp_path):
    script = tmp_path / "metar.cjs"
    script.write_text(METAR_HARNESS)
    run = subprocess.run([NODE, str(script), str(ROOT / "api" / "metar.js")], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out["ok"]["code"] == 200 and "s-maxage=600" in out["ok"]["cache"]
    assert "ids=VOMM" in out["ok"]["asked"]
    assert [o["ts"] for o in out["ok"]["body"]["obs"]] == [1797298800, 1797300600]    # oldest first, broken dropped
    assert out["down"] == {"code": 502, "cache": "no-store"}
