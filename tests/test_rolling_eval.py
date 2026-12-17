"""Rolling-origin evaluation, the weather ablation and train() end to end, on synthetic arrivals."""

import json

import numpy as np
import pandas as pd
import pytest

from holdingpattern.enrich.metar import metar_frame
from holdingpattern.ml.features import WEATHER_FEATURES, build_training_frame
from holdingpattern.ml.train import rolling_evaluation, rolling_weeks, train

TZ = "Asia/Kolkata"
START = pd.Timestamp("2026-10-01T00:00", tz=TZ).timestamp()
DAY = 86400.0


def synthetic_frame(days: int = 42, per_day: int = 50, seed: int = 3) -> pd.DataFrame:
    """A training frame where rain adds 6 minutes and inbound traffic 0.5 minute per aircraft."""
    rng = np.random.default_rng(seed)
    n = days * per_day
    ts = np.sort(START + rng.uniform(0, days * DAY, n))
    hour = ((ts - START) % DAY) / 3600.0
    inbound = rng.poisson(6, n).astype(float)
    # rain comes in spells of a few hours, so it is not just noise on single arrivals
    rain = ((np.floor((ts - START) / 10800) * 7919) % 5 == 0).astype(float)
    y = 0.5 * inbound + 6.0 * rain + rng.normal(0, 0.8, n)
    held = (y > np.quantile(y, 0.9)).astype(int)
    return pd.DataFrame({
        "asma100_entry_ts": ts, "asma100_add_min": y, "held": held, "hold_min": np.where(held == 1, y * 0.6, 0.0),
        "hour_sin": np.sin(2 * np.pi * hour / 24), "hour_cos": np.cos(2 * np.pi * hour / 24),
        "inbound_100nm": inbound, "has_rain": rain, "has_ts": 0.0, "wind_kt": rng.uniform(0, 15, n),
    })


FEATS = ["hour_sin", "hour_cos", "inbound_100nm", "has_rain", "has_ts", "wind_kt"]


def test_rolling_weeks_are_contiguous_local_weeks():
    data = synthetic_frame()
    weeks = rolling_weeks(data["asma100_entry_ts"], TZ, 4)
    assert len(weeks) == 4
    for (a, b), (c, _) in zip(weeks, weeks[1:]):
        assert b - a == 7 * DAY and b == c
    for a, _ in weeks:
        local = pd.Timestamp(a, unit="s", tz="UTC").tz_convert(TZ)
        assert (local.hour, local.minute) == (0, 0)
    assert weeks[-1][0] <= data["asma100_entry_ts"].max() < weeks[-1][1]


@pytest.fixture(scope="module")
def rolled():
    data = synthetic_frame()
    return data, rolling_evaluation(data, FEATS, TZ, n_weeks=4, min_train=200, weather_features=WEATHER_FEATURES)


def test_rolling_evaluation_never_trains_on_the_test_week(rolled):
    data, res = rolled
    weeks = res["weeks"]
    assert len(weeks) == 4 and all("model_mae_min" in w for w in weeks)
    for w in weeks:
        a = pd.Timestamp(w["start"], tz="UTC").timestamp()
        b = pd.Timestamp(w["end"], tz="UTC").timestamp()
        assert w["n_train"] == int((data["asma100_entry_ts"] < a).sum())
        assert w["n_test"] == int(((data["asma100_entry_ts"] >= a) & (data["asma100_entry_ts"] < b)).sum())
    for w, nxt in zip(weeks, weeks[1:]):
        assert nxt["n_train"] == w["n_train"] + w["n_test"]
    s = res["summary"]
    assert s["weeks_scored"] == 4 and s["n_test"] == sum(w["n_test"] for w in weeks)
    assert s["model_mae_min"] < min(s["baseline_median_mae_min"], s["baseline_hour_of_day_mae_min"])
    assert s["weeks_model_beats_best_baseline"] == 4
    assert 0.5 < s["hold_roc_auc"] <= 1.0


def test_weather_ablation_and_wet_dry_split(rolled):
    _, res = rolled
    ab = res["ablation"]
    assert set(ab["features_removed"]) == {"has_rain", "has_ts", "wind_kt"}
    # rain drives 6 minutes of the target, so taking weather away must hurt
    assert ab["weather_gain_min"] > 0.5
    by = res["by_weather"]
    assert set(by) == {"wet", "dry"}
    assert by["wet"]["n"] + by["dry"]["n"] == res["summary"]["n_test"]
    assert by["wet"]["model_without_weather_mae_min"] > by["wet"]["model_mae_min"]
    assert by["wet"]["mean_actual_min"] > by["dry"]["mean_actual_min"]


def test_rolling_evaluation_without_weather_has_no_ablation():
    data = synthetic_frame()
    feats = ["hour_sin", "hour_cos", "inbound_100nm"]
    res = rolling_evaluation(data, feats, TZ, n_weeks=2, min_train=200, weather_features=WEATHER_FEATURES)
    assert "ablation" not in res and "by_weather" not in res
    assert res["summary"]["weeks_scored"] == 2


def test_rolling_evaluation_skips_weeks_with_too_little_history():
    data = synthetic_frame(days=21)
    res = rolling_evaluation(data, FEATS, TZ, n_weeks=4, min_train=10_000)
    assert all("skipped" in w for w in res["weeks"])
    assert "summary" not in res


# --------------------------------------------------------------------------- train() end to end

class FakeStore:
    def __init__(self, tables: dict[str, pd.DataFrame]):
        self.tables = tables

    def read(self, table: str) -> pd.DataFrame:
        return self.tables[table].copy()


def synthetic_store(days: int = 35, per_day: int = 40, seed: int = 11) -> FakeStore:
    rng = np.random.default_rng(seed)
    n = days * per_day
    entry = np.sort(START + rng.uniform(0, days * DAY, n))
    rain = ((np.floor((entry - START) / 10800) * 7919) % 5 == 0)
    add_s = (rng.gamma(2.0, 60.0, n) + 360.0 * rain).round()
    unimpeded = 1500.0
    landing = entry + unimpeded + add_s
    hold_s = np.where(add_s > np.quantile(add_s, 0.9), add_s * 0.6, 0.0)
    flights = pd.DataFrame({
        "flight_id": [f"f{i}" for i in range(n)], "callsign": [f"IGO{i % 900}" for i in range(n)],
        "airline": "IGO", "kind": "arrival", "asma100_entry_ts": entry, "landing_ts": landing,
        "t_in100": entry, "t_out100": landing, "t_in40": landing - 600, "t_out40": landing,
        "takeoff_ts": np.nan, "asma100_add_s": add_s, "asma100_s": unimpeded + add_s, "hold_s": hold_s,
        "asma100_sector": rng.choice(["N", "SW", "W"], n), "wake": "M",
        "landing_runway": rng.choice(["07", "25"], n),
    })
    hours = np.arange(START, START + days * DAY, 3600.0)
    raws = []
    for t in hours:
        wet = (np.floor((t - START) / 10800) * 7919) % 5 == 0
        raws.append((t, "VOMM", "VOMM 010000Z 07010KT 3000 TSRA FEW020CB 25/23 Q1008" if wet
                     else "VOMM 010000Z 07008KT 6000 NSC 30/20 Q1010"))
    events = pd.DataFrame(columns=["type", "start_ts", "end_ts"])
    return FakeStore({"flights": flights, "events": events, "metar": metar_frame(raws)})


@pytest.mark.parametrize("with_metar", [True, False])
def test_train_writes_rolling_metrics(cfg, tmp_path, with_metar):
    store = synthetic_store()
    if not with_metar:
        store.tables["metar"] = store.tables["metar"].iloc[0:0]
    metrics = train(store, cfg, tmp_path)
    saved = json.loads((tmp_path / "metrics.json").read_text())
    assert saved["weather_features"] is with_metar
    assert saved["metar_coverage"] == (1.0 if with_metar else 0.0)
    # the single split and its keys are kept next to the new rolling results
    for k in ("model", "baseline_median", "baseline_hour_of_day", "hold_classifier", "feature_importance"):
        assert k in saved
    rolling = saved["rolling"]
    assert len(rolling["weeks"]) == 4 and rolling["summary"]["weeks_scored"] >= 3
    assert ("ablation" in rolling) is with_metar and ("by_weather" in rolling) is with_metar
    if with_metar:
        assert rolling["by_weather"]["wet"]["n"] > 0 and rolling["by_weather"]["dry"]["n"] > 0
    assert metrics["rolling"] == rolling
    assert (tmp_path / "asma_model.joblib").exists()


def test_train_respects_data_start(cfg, tmp_path):
    import copy

    store = synthetic_store()
    later = copy.deepcopy(cfg)
    later["model"]["data_start"] = "2026-10-08"
    metrics = train(store, later, tmp_path)
    first = pd.Timestamp(metrics["data_period"][0], tz="UTC")
    assert first >= pd.Timestamp("2026-10-08T00:00", tz=TZ)
    assert metrics["data_start"] == "2026-10-08"
    arrivals = store.tables["flights"]["asma100_entry_ts"]
    assert metrics["n_arrivals"] == int((arrivals >= pd.Timestamp("2026-10-08", tz=TZ).timestamp()).sum())


def test_lightgbm_wrapper_works_with_permutation_importance():
    import lightgbm as lgb
    from sklearn.inspection import permutation_importance

    from holdingpattern.ml.models import LgbmEstimator

    rng = np.random.default_rng(3)
    x = pd.DataFrame({"a": rng.normal(size=300), "b": rng.normal(size=300)})
    y = 3 * x["a"] + rng.normal(scale=0.1, size=300)
    booster = lgb.train({"objective": "l1", "verbose": -1, "num_leaves": 7}, lgb.Dataset(x, y), num_boost_round=30)
    imp = permutation_importance(LgbmEstimator(booster, ["a", "b"]), x, y, n_repeats=3, random_state=0,
                                 scoring="neg_mean_absolute_error")
    assert imp.importances_mean[0] > imp.importances_mean[1]


# --------------------------------------------------------------------------- one METAR rule for every mode

def test_metar_at_uses_the_report_in_force():
    from holdingpattern.ml.features import METAR_MAX_AGE_S, MetarAt

    m = metar_frame([(1000.0, "VOMM", "VOMM 010000Z 07010KT 9999 NSC 30/20 Q1010"),
                     (2800.0, "VOMM", "VOMM 010030Z 25015KT 3000 TSRA FEW020CB 25/23 Q1008")])
    at = MetarAt(m)
    assert at(999.0) is None
    assert at(1000.0)["wind_kt"] == 10 and at(2799.0)["wind_kt"] == 10
    assert at(2800.0)["has_ts"] and at(2800.0 + METAR_MAX_AGE_S)["has_ts"]
    assert at(2800.0 + METAR_MAX_AGE_S + 1) is None
    assert MetarAt(None)(1000.0) is None and len(MetarAt(m.iloc[0:0])) == 0


def test_live_and_training_weather_inputs_match(cfg):
    from holdingpattern.ml.features import MetarAt, build_training_frame, live_features

    store = synthetic_store(days=3, per_day=20)
    flights, metar = store.read("flights"), store.read("metar")
    frame = build_training_frame(flights, store.read("events"), metar, cfg)
    at = MetarAt(metar)
    wx = ["wind_kt", "vis_m", "has_ts", "has_rain", "has_obscuration", "crosswind_kt"]
    idents = [r["ident"] for r in cfg["airport"]["runways"]]
    for _, row in frame.sample(15, random_state=1).iterrows():
        # the live path is given the active runway the training frame derived
        rw = None if pd.isna(row["runway_idx"]) else idents[int(row["runway_idx"])]
        live = live_features({"arr_runway": rw}, row["asma100_entry_ts"], None, "M", at(row["asma100_entry_ts"]), cfg)
        for k in wx:
            a, b = live[k], row[k]
            assert (pd.isna(a) and pd.isna(b)) or a == pytest.approx(b), k


def test_replays_forecast_arrivals_that_diverted(cfg):
    """A diverted arrival is forecast at its 100 NM crossing (as live), but never trained on."""
    store = synthetic_store(days=3, per_day=20)
    fl = store.tables["flights"]
    t_in = float(fl["asma100_entry_ts"].iloc[30]) + 60
    div = pd.DataFrame([{"flight_id": "div1", "callsign": "IGO2002", "airline": "IGO", "kind": "diversion",
                         "t_in100": t_in, "t_out100": t_in + 3000, "t_in40": np.nan, "t_out40": np.nan,
                         "asma100_entry_ts": np.nan, "landing_ts": np.nan, "takeoff_ts": np.nan, "hold_s": 2440.0,
                         "asma100_add_s": np.nan, "asma100_s": np.nan, "asma100_sector": None, "wake": "M",
                         "landing_runway": None, "diverted_to": "BLR"}])
    flights = pd.concat([fl, div], ignore_index=True)
    events, metar = store.tables["events"], store.tables["metar"]
    train_frame = build_training_frame(flights, events, metar, cfg)
    assert "IGO2002" not in set(train_frame["callsign"])
    replay_frame = build_training_frame(flights, events, metar, cfg, include_diversions=True)
    row = replay_frame[replay_frame["callsign"] == "IGO2002"].iloc[0]
    assert row["asma100_entry_ts"] == t_in and np.isnan(row["asma100_add_min"]) and row["diverted_to"] == "BLR"
    assert row["kind"] == "diversion" and row["hold_min"] == pytest.approx(2440 / 60)
    assert len(replay_frame) == len(train_frame) + 1
