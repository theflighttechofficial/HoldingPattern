"""The full forecast: 80% range, hold chance, expected hold minutes, fuel and CO2, and the reasons."""

import json

import joblib
import numpy as np
import pandas as pd
import pytest
from test_pipeline import arrival_with_hold

from holdingpattern.bus.memory import MemoryBus
from holdingpattern.ml.explain import describe, reasons
from holdingpattern.ml.models import (
    fit_bundle, fuel_flow_for, fuel_flow_table, lightgbm_available, predict_frame, range_adjustment,
)
from holdingpattern.ml.predict import Predictor
from holdingpattern.ml.train import calibration_table, hold_scores, range_scores
from holdingpattern.processing.stream import StreamProcessor
from holdingpattern.storage.duck import DuckDBStore

FEATS = ["hour_sin", "hour_cos", "inbound_100nm", "holding_now", "has_rain", "wind_kt"]
KEYS = {"p10", "p50", "p90", "hold_prob", "exp_hold_min", "exp_fuel_kg", "exp_co2_kg", "reasons"}


def frame(n: int = 3000, seed: int = 5) -> pd.DataFrame:
    """Arrivals whose delay and spread grow with traffic; heavy traffic makes holds likely."""
    rng = np.random.default_rng(seed)
    hour = rng.uniform(0, 24, n)
    inbound = rng.poisson(6, n).astype(float)
    rain = (rng.uniform(size=n) < 0.2).astype(float)
    y = 0.4 * inbound + 3 * rain + rng.gamma(1.5, 0.3 + 0.15 * inbound)
    held = (rng.uniform(size=n) < 1 / (1 + np.exp(-(inbound - 11)))).astype(int)
    df = pd.DataFrame({
        "asma100_entry_ts": 1_790_000_000 + np.arange(n) * 600.0, "asma100_add_min": y, "held": held,
        "hold_min": np.where(held == 1, 4 + 1.5 * inbound, 0.0),
        "hour_sin": np.sin(2 * np.pi * hour / 24), "hour_cos": np.cos(2 * np.pi * hour / 24),
        "inbound_100nm": inbound, "holding_now": rng.poisson(0.3, n).astype(float), "has_rain": rain,
        "wind_kt": rng.uniform(0, 20, n), "typecode": rng.choice(["A20N", "A21N", "AT76", "B77W", None], n),
    })
    df["hold_fuel_kg"] = np.where(df["typecode"] == "A20N", 13.0, np.where(df["typecode"] == "A21N", 19.0, 10.0)) * df["hold_min"]
    df.loc[df["typecode"].isna(), "hold_fuel_kg"] = np.nan
    return df


@pytest.fixture(scope="module")
def bundle():
    df = frame()
    b = fit_bundle(df.iloc[:2400], FEATS, "test")
    b["runways"] = ["07", "25", "12", "30"]
    return df, b


def test_range_always_brackets_the_median(bundle):
    df, b = bundle
    test = df.iloc[2400:].copy()
    test.loc[test.index[:50], "wind_kt"] = np.nan        # missing inputs too
    p = predict_frame(b, test, test["typecode"].tolist())
    assert (p["p10"] <= p["p50"]).all() and (p["p50"] <= p["p90"]).all()
    assert p["hold_prob"].between(0, 1).all()
    assert (p["exp_hold_min"] >= 0).all()
    ok = p["exp_fuel_kg"].notna()
    assert np.allclose(p.loc[ok, "exp_co2_kg"], 3.16 * p.loc[ok, "exp_fuel_kg"])


def test_range_covers_about_80_percent_out_of_sample(bundle):
    df, b = bundle
    test = df.iloc[2400:]
    p = predict_frame(b, test)
    s = range_scores(test["asma100_add_min"], p["p10"], p["p50"], p["p90"])
    assert 0.72 <= s["coverage_p10_p90"] <= 0.9
    assert s["pinball_p10"] > 0 and s["pinball_p90"] > 0


def test_conformal_adjustment_widens_a_range_that_is_too_narrow():
    df = frame(4000, seed=9)
    b = fit_bundle(df.iloc[:3000], FEATS, "t", with_explainer=False)
    test, y = df.iloc[3000:], df.iloc[3000:]["asma100_add_min"]
    p = predict_frame(b, test)
    adjusted = float(np.mean((y >= p["p10"]) & (y <= p["p90"])))
    raw = dict(b, range_adjust_min=0.0)
    p0 = predict_frame(raw, test)
    unadjusted = float(np.mean((y >= p0["p10"]) & (y <= p0["p90"])))
    # the raw quantile models under-cover; the conformal step brings the range to about 80%
    assert b["range_adjust_min"] > 0 and unadjusted < 0.78 and 0.78 <= adjusted <= 0.88
    assert range_adjustment(df.iloc[:100], FEATS) == 0.0   # too few rows to calibrate


@pytest.mark.skipif(not lightgbm_available(), reason="lightgbm not installed")
def test_contributions_add_up_to_the_prediction(bundle):
    from holdingpattern.ml.models import lgbm_contributions, lgbm_predict

    df, b = bundle
    test = df.iloc[2400:]
    contrib = lgbm_contributions(b["explainer"], test, FEATS)
    assert contrib.shape == (len(test), len(FEATS) + 1)
    assert np.max(np.abs(contrib.sum(axis=1) - lgbm_predict(b["explainer"], test, FEATS))) < 1e-6


@pytest.mark.skipif(not lightgbm_available(), reason="lightgbm not installed")
def test_predictor_returns_the_whole_forecast(bundle, tmp_path):
    df, b = bundle
    joblib.dump(b, tmp_path / "asma_model.joblib")
    pred = Predictor.maybe_load(tmp_path)
    row = df.iloc[2500][FEATS].to_dict() | {"inbound_100nm": 14.0}
    out = pred.predict(row, typecode="A21N")
    assert KEYS <= set(out)
    assert out["p10"] <= out["p50"] <= out["p90"]
    assert out["pred_asma_add_min"] == pytest.approx(out["p50"], abs=0.01) and out["pred_hold_prob"] == out["hold_prob"]
    assert len(out["reasons"]) == 3
    assert all(r["text"].endswith(" min") for r in out["reasons"])
    mins = [abs(r["min"]) for r in out["reasons"]]
    assert mins == sorted(mins, reverse=True)
    assert any("arrivals already inbound" in r["text"] for r in out["reasons"])
    # the busy arrival is forecast to hold more than a quiet one
    quiet = pred.predict(row | {"inbound_100nm": 1.0}, typecode="A21N")
    assert out["hold_prob"] > quiet["hold_prob"] and out["exp_fuel_kg"] > quiet["exp_fuel_kg"]


def test_old_bundles_still_predict(bundle, tmp_path):
    df, b = bundle
    old = {"regressor": b["regressor"], "classifier": b["classifier"], "features": FEATS, "version": "old"}
    joblib.dump(old, tmp_path / "asma_model.joblib")
    out = Predictor(tmp_path / "asma_model.joblib").predict(df.iloc[0][FEATS].to_dict())
    assert out["p10"] is None and out["p90"] is None and out["reasons"] == [] and out["exp_hold_min"] is None
    assert out["p50"] is not None and out["hold_prob"] is not None


def test_reason_sentences():
    feats = {"inbound_100nm": 11.0, "hour_sin": 1.0, "hour_cos": 0.0, "holding_now": 0.0, "has_ts": 1.0,
             "vis_m": 3000.0, "sector_idx": 6.0, "runway_idx": 0.0, "recent_add_min": float("nan")}
    names = ["inbound_100nm", "hour_sin", "hour_cos", "holding_now", "has_ts", "vis_m", "sector_idx", "runway_idx",
             "recent_add_min"]
    contrib = np.array([3.21, 0.4, 0.5, -0.2, 1.0, 0.1, -1.5, 0.05, 0.0, 2.5])
    r = reasons(contrib, names, feats, top=3, runways=["07", "25"])
    assert [x["text"] for x in r] == ["11 arrivals already inbound: +3.2 min", "arriving from the west: -1.5 min",
                                     "thunderstorm or towering cloud reported: +1.0 min"]
    # hour sine and cosine are one reason, with the clock time
    r = reasons(np.array([0.0, 2.0, 2.0, 0, 0, 0, 0, 0, 0, 0]), names, feats, top=1)
    assert r[0]["text"] == "time of day (06:00): +4.0 min" and r[0]["feature"] == "time_of_day"
    assert describe("holding_now", feats) == "nobody holding now"
    assert describe("runway_idx", feats, ["07", "25"]) == "runway 07 in use"
    assert describe("recent_add_min", feats) == "no recent landings to compare with"
    assert describe("inbound_100nm", {"inbound_100nm": 1.0}) == "1 arrival already inbound"


def test_hold_scores_and_calibration():
    rng = np.random.default_rng(1)
    prob = rng.uniform(0, 1, 5000)
    held = (rng.uniform(size=5000) < prob).astype(int)
    s = hold_scores(held, prob, base_rate=float(held.mean()))
    assert s["roc_auc"] > 0.7 and s["brier"] < s["brier_base_rate"] and s["brier_skill"] > 0
    cal = calibration_table(held, prob)
    assert len(cal) == 10 and sum(c["n"] for c in cal) == 5000
    for c in cal:     # perfectly calibrated input: observed rate within a few points of the forecast
        assert abs(c["observed"] - c["mean_forecast"]) < 0.06


def test_fuel_flow_table_prefers_measured_holds():
    df = frame()
    t = fuel_flow_table(df)
    assert t["per_type_kg_min"]["A20N"] == pytest.approx(13.0) and t["per_type_kg_min"]["A21N"] == pytest.approx(19.0)
    assert {"A20N", "A21N", "AT76", "B77W"} <= set(t["measured_types"])
    assert fuel_flow_for(t, None) == t["default_kg_min"]
    assert fuel_flow_for(t, "ZZZZ") == t["default_kg_min"]
    assert fuel_flow_for(None, "A20N") is None
    # a type with no holds of its own falls back to OpenAP, scaled to the measured holds (needs openap)
    one = df[df["typecode"] != "B77W"]
    t2 = fuel_flow_table(pd.concat([one, df[df["typecode"] == "B77W"].assign(hold_min=0.0)]))
    if t2["per_type_kg_min"].get("B77W") is not None:
        assert "B77W" not in t2["measured_types"] and t2["per_type_kg_min"]["B77W"] > t2["per_type_kg_min"]["A21N"]


def test_old_duckdb_files_get_the_new_prediction_columns(tmp_path):
    import duckdb

    path = tmp_path / "old.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE predictions (flight_id VARCHAR, icao VARCHAR, callsign VARCHAR, ts TIMESTAMPTZ, "
                "model_version VARCHAR, pred_hold_min DOUBLE, pred_hold_prob DOUBLE, pred_asma_add_min DOUBLE, "
                "features VARCHAR, PRIMARY KEY (flight_id))")
    con.close()
    store = DuckDBStore(path)
    store.write("predictions", pd.DataFrame([{"flight_id": "a-1", "icao": "a", "ts": 1.0, "pred_p10_min": 1.5,
                                              "reasons": json.dumps([{"text": "x"}])}]))
    back = store.read("predictions")
    assert back.loc[0, "pred_p10_min"] == 1.5 and json.loads(back.loc[0, "reasons"]) == [{"text": "x"}]


@pytest.mark.skipif(not lightgbm_available(), reason="lightgbm not installed")
def test_stream_processor_publishes_the_whole_forecast(cfg, tmp_path, bundle):
    from holdingpattern.ml.features import FEATURES, SECTOR_INDEX

    # a bundle over the real feature list, so live_features() feeds it directly
    df, _ = bundle
    rng = np.random.default_rng(2)
    full = df.copy()
    for f in FEATURES:
        if f not in full:
            full[f] = rng.uniform(0, 3, len(full))
    full["sector_idx"] = float(SECTOR_INDEX["W"])
    full["runway_idx"] = rng.integers(0, 4, len(full)).astype(float)   # categorical: small integers
    b = fit_bundle(full.iloc[:2000], FEATURES, "stream-test")
    joblib.dump(b, tmp_path / "asma_model.joblib")
    store = DuckDBStore(tmp_path / "s.duckdb")
    bus = MemoryBus()
    proc = StreamProcessor(cfg, store, bus=bus, predictor=Predictor.maybe_load(tmp_path))
    track = arrival_with_hold(cfg, icao="800aaa", callsign="IGO123").assign(typecode="A21N")
    rows = track.astype(object).where(track.notna(), None).to_dict("records")
    for i in range(0, len(rows), 3):
        proc.on_positions(rows[i:i + 3])
    proc.tick(rows[-1]["ts"] + 400)
    proc.flush()
    msgs = [m for m in bus.poll_batch() if m.get("type") == "prediction"]
    assert len(msgs) == 1
    m = msgs[0]
    assert m["pred_p10_min"] <= m["pred_asma_add_min"] <= m["pred_p90_min"]
    assert m["typecode"] == "A21N" and m["pred_fuel_kg"] is not None and len(m["reasons"]) == 3
    stored = store.read("predictions")
    assert len(stored) == 1 and len(json.loads(stored.loc[0, "reasons"])) == 3


def test_bundle_works_without_lightgbm(bundle, tmp_path, monkeypatch):
    """The twin is stored as model text, so a server without LightGBM still forecasts (without reasons)."""
    from holdingpattern.ml import models

    df, b = bundle
    joblib.dump(dict(b, main="lightgbm"), tmp_path / "asma_model.joblib")
    monkeypatch.setattr(models, "lightgbm_available", lambda: False)
    out = Predictor(tmp_path / "asma_model.joblib").predict(df.iloc[0][FEATS].to_dict(), typecode="A20N")
    assert out["reasons"] == [] and out["p10"] <= out["p50"] <= out["p90"] and out["exp_fuel_kg"] is not None
