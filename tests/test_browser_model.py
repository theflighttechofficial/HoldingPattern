"""The browser forecast: exported trees evaluated by site/js/predict.js must equal Python (needs Node.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

from holdingpattern.ml.export import export_model
from holdingpattern.ml.features import FEATURES
from holdingpattern.ml.models import fit_bundle
from holdingpattern.ml.turnaround import TURN_FEATURES, fit_turnaround, turn_features, vocabulary

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node.js not installed")


def frame(n: int = 2500, seed: int = 4) -> pd.DataFrame:
    """Every real input, with categorical sectors/runways, missing values and weather."""
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({f: rng.uniform(0, 10, n) for f in FEATURES})
    hour = rng.uniform(0, 24, n)
    df["hour_sin"], df["hour_cos"] = np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)
    df["dow"] = rng.integers(0, 7, n).astype(float)
    df["inbound_100nm"] = rng.poisson(6, n).astype(float)
    df["holding_now"] = rng.poisson(0.4, n).astype(float)
    df["sector_idx"] = rng.integers(0, 8, n).astype(float)
    df["runway_idx"] = rng.choice([0.0, 1.0, 2.0, np.nan], n, p=[0.45, 0.45, 0.05, 0.05])
    df["wake_heavy"] = (rng.uniform(size=n) < 0.1).astype(float)
    for f in ("has_ts", "has_rain", "has_obscuration"):
        df[f] = (rng.uniform(size=n) < 0.2).astype(float)
    for f in ("recent_add_min", "gust_kt", "ceiling_ft", "crosswind_kt"):
        df.loc[rng.uniform(size=n) < 0.3, f] = np.nan
    y = (0.5 * df["inbound_100nm"] + 2 * df["has_ts"] + 0.4 * (df["sector_idx"] == 6) + df["recent_add_min"].fillna(2) * 0.3
         + rng.gamma(1.5, 0.6, n))
    df["asma100_entry_ts"] = 1_790_000_000 + np.arange(n) * 600.0
    df["asma100_add_min"] = y
    df["held"] = (rng.uniform(size=n) < 1 / (1 + np.exp(-(df["inbound_100nm"] - 10)))).astype(int)
    df["hold_min"] = np.where(df["held"] == 1, 5 + df["inbound_100nm"], 0.0)
    df["typecode"] = rng.choice(["A20N", "A21N", "AT76", "B77W", "ZZZZ", None], n)
    df["hold_fuel_kg"] = np.where(df["held"] == 1, 15 * df["hold_min"], np.nan)
    # for the turnaround forecast: callsigns (one airline the model never saw), 1500 s unimpeded, minutes on the ground
    df["callsign"] = [f"{a}{100 + i % 800}" for i, a in enumerate(rng.choice(["IGO", "AIC", "UAE", "AKJ"], n))]
    df["unimpeded_s"] = 1500.0
    df["turnaround_min"] = 50 + 20 * (df["callsign"].str[:3] == "UAE") + 3 * df["dow"] + rng.gamma(2.0, 5.0, n)
    df["paired"] = rng.uniform(size=n) < 0.88
    df.loc[~df["paired"], "turnaround_min"] = np.nan
    return df


def turnaround_model(df: pd.DataFrame) -> dict:
    vocab = vocabulary(df)
    eta = df["asma100_entry_ts"] + df["unimpeded_s"] + df["asma100_add_min"] * 60
    x = pd.DataFrame([turn_features(p, e, c, t, w, vocab, "Asia/Kolkata") for p, e, c, t, w in
                      zip(df["asma100_add_min"], eta, df["callsign"], df["typecode"], df["wake_heavy"])], index=df.index)
    frame = pd.concat([df[["turnaround_min", "paired", "callsign", "typecode"]], x], axis=1)
    frame["al"] = frame["callsign"].str[:3]
    return fit_turnaround(frame, TURN_FEATURES, vocab)


@pytest.fixture(scope="module")
def model_dir(tmp_path_factory, cfg):
    df = frame()
    bundle = fit_bundle(df.iloc[:2000], FEATURES, "browser-test")
    bundle["runways"] = [str(r["ident"]) for r in cfg["airport"]["runways"]]
    bundle["turnaround"] = turnaround_model(df.iloc[:2000][~df.iloc[:2000]["callsign"].str.startswith("AKJ")])
    d = tmp_path_factory.mktemp("model")
    joblib.dump(bundle, d / "asma_model.joblib")
    test = df.iloc[2000:].copy()
    # categories never seen in training and missing values must follow the same path in both languages
    test.iloc[:20, test.columns.get_loc("sector_idx")] = 9.0
    test.iloc[20:40, test.columns.get_loc("runway_idx")] = 3.0
    test.iloc[40:60, test.columns.get_loc("inbound_100nm")] = np.nan
    test[FEATURES + ["typecode", "callsign", "asma100_entry_ts", "unimpeded_s"]].reset_index(drop=True).to_parquet(
        d / "test_features.parquet", index=False)
    (d / "asma_reference.json").write_text(json.dumps({"100": {"ring_nm": 100, "q": 0.2, "min_n": 8,
                                                                "levels": {"all": {"all": 1500.0}}}}))
    return d


def test_export_is_plain_json_with_every_model(model_dir, cfg, tmp_path):
    res = export_model(model_dir, tmp_path / "trees.json", tmp_path / "check.json", cfg)
    doc = json.loads((tmp_path / "trees.json").read_text())
    assert set(doc["models"]) >= {"p50", "q10", "q90", "hold", "hold_min", "explain"}
    assert doc["features"] == FEATURES and doc["categorical"] == ["sector_idx", "runway_idx"]
    assert doc["asma_ref"]["levels"]["all"]["all"] == 1500.0 and doc["runwayHeadings"]["07"] == 71.0
    # the browser has no OpenAP: types without measured holds get a level-holding flow in the file
    assert doc["fuel"]["openap_level_kg_min"] or doc["fuel"]["per_type_kg_min"]
    assert res["check_rows"] == 500
    assert any("c" in t for t in doc["models"]["p50"]["trees"])          # categorical splits are exported
    T = doc["turnaround"]
    assert T["features"] == TURN_FEATURES and T["categorical"] == ["airline_idx", "type_idx"]
    assert "AKJ" not in T["vocab"]["airlines"] and {"turn", "depart"} <= set(T)
    assert len(doc["hour_table"]) == 1440 and doc["hour_table"][0] == [0.0, 1.0]
    check = json.loads((tmp_path / "check.json").read_text())
    assert len(check["turn"]["expected"]["turn_min"]) == 500


@needs_node
def test_javascript_forecast_equals_python(model_dir, cfg, tmp_path):
    export_model(model_dir, tmp_path / "trees.json", tmp_path / "check.json", cfg)
    out = subprocess.run([NODE, str(ROOT / "scripts" / "check-model.mjs"), str(tmp_path / "trees.json"),
                          str(tmp_path / "check.json")], capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "OK: the browser forecast matches Python" in out.stdout
    assert "turnaround (500 arrivals)" in out.stdout


@needs_node
def test_check_script_catches_a_wrong_model(model_dir, cfg, tmp_path):
    export_model(model_dir, tmp_path / "trees.json", tmp_path / "check.json", cfg)
    doc = json.loads((tmp_path / "trees.json").read_text())
    doc["models"]["p50"]["base"] += 0.5
    (tmp_path / "trees.json").write_text(json.dumps(doc))
    out = subprocess.run([NODE, str(ROOT / "scripts" / "check-model.mjs"), str(tmp_path / "trees.json"),
                          str(tmp_path / "check.json")], capture_output=True, text=True, timeout=300)
    assert out.returncode == 1 and "p50" in out.stderr


@needs_node
def test_check_script_catches_a_wrong_turnaround_model(model_dir, cfg, tmp_path):
    export_model(model_dir, tmp_path / "trees.json", tmp_path / "check.json", cfg)
    doc = json.loads((tmp_path / "trees.json").read_text())
    doc["turnaround"]["turn"]["base"] += 0.5
    (tmp_path / "trees.json").write_text(json.dumps(doc))
    out = subprocess.run([NODE, str(ROOT / "scripts" / "check-model.mjs"), str(tmp_path / "trees.json"),
                          str(tmp_path / "check.json")], capture_output=True, text=True, timeout=300)
    assert out.returncode == 1 and "turnaround turn_min" in out.stderr


ENGINE_HARNESS = r"""
const { readFileSync } = require('node:fs');
const { pathToFileURL } = require('node:url');
(async () => {
  const [enginePath, predictPath, modelPath] = process.argv.slice(2);
  const { LiveEngine } = await import(pathToFileURL(enginePath));
  const { Forecaster } = await import(pathToFileURL(predictPath));
  const fc = new Forecaster(JSON.parse(readFileSync(modelPath, 'utf8')));
  const apt = { lat: 12.990005, lon: 80.169296, elevation_ft: 52, iata: 'MAA', icao: 'VOMM' };
  const e = new LiveEngine(apt, [{ ident: '07', heading: 71 }, { ident: '25', heading: 251 }]);
  const metar = { ts: 0, wind_dir: 250, wind_kt: 12, gust_kt: null, vis_m: 3000, ceiling_ft: 2000, has_ts: true, has_rain: true, has_obscuration: false };
  e.setForecaster(fc, () => metar);
  const feed = [];
  // IGO123 flies in from the west at 230 kt, descending, crosses 100 NM, then lands; a second arrival is already inbound
  const t0 = 1797300000, dist0 = 104;
  let lastTs = 0;
  for (let k = 0; k <= 200; k++) {
    const ts = t0 + k * 15;
    const d = Math.max(0, dist0 - k * 0.6);           // NM from the airport
    const lon = apt.lon - d / 60 / Math.cos(apt.lat * Math.PI / 180);
    const ground = d === 0 ? 1 : 0;
    const alt = ground ? null : Math.max(200, 8000 * d / dist0);
    const ac = [['800aaa', 'IGO123', 'A21N', apt.lat, lon, alt, ground, ground ? 20 : 230, 90, -800, null, 0],
                ['800bbb', 'AIC456', 'A320', apt.lat + 0.5, apt.lon - 0.5, 9000, 0, 250, 135, -900, null, 0]];
    const out = e.ingest({ now: ts, source: 'test', ac });
    feed.push(...out.feed); lastTs = ts;
    if (ground && k > 0) break;
  }
  // 75 minutes parked at the airport, then the same airframe takes off again as IGO124
  const t1 = lastTs;
  for (let k = 1; k <= 76; k++) {
    const ts = t1 + k * 60, air = k === 76;
    const ac = [['800aaa', air ? 'IGO124' : 'IGO123', 'A21N', apt.lat, apt.lon + (air ? 0.01 : 0), air ? 600 : null, air ? 0 : 1,
                 air ? 160 : 0, 71, air ? 2000 : 0, null, 0]];
    feed.push(...e.ingest({ now: ts, source: 'test', ac }).feed);
  }
  console.log(JSON.stringify(feed.filter(f => f.kind.startsWith('prediction'))));
})();
"""


@needs_node
def test_live_engine_forecasts_at_100_nm_and_scores_the_landing(model_dir, cfg, tmp_path):
    export_model(model_dir, tmp_path / "trees.json", None, cfg)
    harness = tmp_path / "h.cjs"
    harness.write_text(ENGINE_HARNESS)
    js = ROOT / "src" / "holdingpattern" / "web" / "static" / "js"
    out = subprocess.run([NODE, str(harness), str(js / "engine.js"), str(js / "predict.js"), str(tmp_path / "trees.json")],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    items = json.loads(out.stdout)
    pred = [i for i in items if i["kind"] == "prediction"]
    upd = [i for i in items if i["kind"] == "prediction_update"]
    assert len(pred) == 1 and pred[0]["c"] == "IGO123" and pred[0]["lo"] <= pred[0]["pred"] <= pred[0]["hi"]
    assert len(pred[0]["why"]) == 3 and 0 <= pred[0]["prob"] <= 1 and pred[0]["warm"] is True
    assert upd[0]["actual"] is not None and upd[0]["land"] > pred[0]["ts"]
    # transit time minus the 1500 s unimpeded reference
    assert upd[0]["actual"] == pytest.approx((upd[0]["land"] - pred[0]["ts"] - 1500) / 60, abs=0.06)
    # the next take-off: forecast with the arrival (expected landing + minutes on the ground), scored at take-off
    p = pred[0]
    assert p["dep"] > p["ts"] + 1500 and 0 <= p["dp"] <= 1 and p["tm"] > 0
    assert p["dep"] == pytest.approx(p["ts"] + 1500 + p["pred"] * 60 + p["tm"] * 60, abs=60)
    assert len(upd) == 2 and upd[1]["dep_act"] == pytest.approx(upd[0]["land"] + 76 * 60, abs=1)
