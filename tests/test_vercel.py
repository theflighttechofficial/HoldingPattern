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
