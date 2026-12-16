"""Turnaround: pairing landings with the same airframe's next take-off, the forecast, and the live paths."""

import json

import joblib
import numpy as np
import pandas as pd
import pytest
from synthetic import final_approach, fly
from test_rolling_eval import START, synthetic_store

from holdingpattern.bus.memory import MemoryBus
from holdingpattern.ml.features import FEATURES
from holdingpattern.ml.predict import Predictor
from holdingpattern.ml.train import train
from holdingpattern.ml.turnaround import (
    TURN_FEATURES, airline_code, evaluate_and_fit, fit_turnaround, pair_turnarounds, pairing_summary, spot_check,
    turn_features, vocabulary,
)
from holdingpattern.processing.analyze import analyze_aircraft, results_to_frames

T0 = 1_794_200_000.0


def departure(cfg, t0, icao, callsign, runway="25", taxi_s=300):
    """Taxi, take-off roll and climb-out from a runway."""
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == runway)
    segs = [{"dur": taxi_s, "gs": 10, "ground": True}, {"dur": 40, "gs": 80, "ground": True},
            {"dur": 400, "gs": 200, "vs": 2500}]
    return fly(rw["lat"], rw["lon"], 52, rw["heading_true"], segs, t0=t0, icao=icao, callsign=callsign)[0]


def landing(cfg, t0, icao, callsign):
    df, (_, _, _, _, t_end) = final_approach(cfg, "07", start_nm=30.0, icao=icao, callsign=callsign, t0=t0)
    return df, t_end


def analysed(cfg, *traces) -> pd.DataFrame:
    flights = []
    for tr in traces:
        f, _ = results_to_frames(analyze_aircraft(pd.concat(tr, ignore_index=True), cfg))
        flights.append(f)
    return pd.concat(flights, ignore_index=True)


@pytest.fixture(scope="module")
def synthetic_flights(cfg):
    """Four airframes flown through the real analysis:
    A lands and takes off 70 min later; B lands and stays 7 hours; C lands, is not seen leaving, lands again 3 h
    later and then takes off; D (another airframe) takes off right after A lands."""
    a_land, a_end = landing(cfg, T0, "800001", "IGO101")
    a_dep = departure(cfg, a_end + 70 * 60, "800001", "IGO102")
    b_land, b_end = landing(cfg, T0 + 600, "800002", "AIC201")
    b_dep = departure(cfg, b_end + 7 * 3600, "800002", "AIC202")
    c_land, c_end = landing(cfg, T0 + 1200, "800003", "AXB301")
    c_land2, c_end2 = landing(cfg, c_end + 3 * 3600, "800003", "AXB303")
    c_dep = departure(cfg, c_end2 + 40 * 60, "800003", "AXB304")
    d_dep = departure(cfg, a_end + 60, "800004", "SEJ401")
    return analysed(cfg, [a_land, a_dep], [b_land, b_dep], [c_land, c_land2, c_dep], [d_dep])


def test_pairing_on_synthetic_tracks(synthetic_flights):
    fl = synthetic_flights
    assert sorted(fl["kind"].value_counts().items()) == [("arrival", 4), ("departure", 4)]
    pairs = pair_turnarounds(fl).set_index("callsign")
    assert len(pairs) == 4
    # A: next take-off of the same airframe, 70 min after landing plus the 5 min taxi out
    assert pairs.loc["IGO101", "dep_callsign"] == "IGO102"
    assert pairs.loc["IGO101", "turnaround_min"] == pytest.approx(75, abs=2)
    # B: 7 hours on the ground is beyond the 6 h window
    assert not pairs.loc["AIC201", "paired"] and np.isnan(pairs.loc["AIC201", "turnaround_min"])
    # C: landed again before its next take-off, so the first landing stays unpaired and the second pairs
    assert not pairs.loc["AXB301", "paired"]
    assert pairs.loc["AXB303", "dep_callsign"] == "AXB304"
    # D's take-off never pairs with another airframe's landing
    assert "SEJ401" not in set(pairs["dep_callsign"].dropna())

    s = pairing_summary(pairs.reset_index(), min_turns=1)
    assert s["n_landings"] == 4 and s["n_paired"] == 2 and s["pairing_rate"] == 0.5
    assert {r["airline"] for r in s["by_airline"]} == {"IndiGo", "Air India Express"}


def test_spot_check_lists_pairs_with_local_times(synthetic_flights, tmp_path):
    pairs = pair_turnarounds(synthetic_flights)
    sc = spot_check(pairs, "Asia/Kolkata", n=50)
    assert len(sc) == 2 and set(sc["ok"]) == {""}
    assert sc["landed_local"].str.match(r"\d{4}-\d\d-\d\d \d\d:\d\d").all()
    sc.to_csv(tmp_path / "x.csv", index=False)


def test_pairing_handles_missing_columns_and_empty_frames():
    assert pair_turnarounds(pd.DataFrame()).empty
    assert pair_turnarounds(pd.DataFrame({"kind": ["arrival"], "landing_ts": [1.0]})).empty
    s = pairing_summary(pair_turnarounds(pd.DataFrame()))
    assert s["n_landings"] == 0 and s["pairing_rate"] is None


def test_airline_code_and_features():
    assert airline_code("IGO2002") == "IGO" and airline_code("VT-ABC") is None and airline_code(None) is None
    vocab = {"airlines": ["AIC", "IGO"], "types": ["A20N"]}
    f = turn_features(2.5, T0, "IGO123", "A20N", 0.0, vocab, "Asia/Kolkata")
    assert list(f) == TURN_FEATURES
    assert f["airline_idx"] == 1.0 and f["type_idx"] == 0.0 and f["pred_add_min"] == 2.5
    g = turn_features(2.5, float("nan"), "XYZ9", "B77W", 1.0, vocab, "Asia/Kolkata")
    assert np.isnan(g["airline_idx"]) and np.isnan(g["type_idx"]) and np.isnan(g["eta_hour_sin"])


# --------------------------------------------------------------------------- the forecast

def turn_data(n: int = 3000, seed: int = 2):
    """A delay training frame plus pairs, where minutes on the ground depend on airline and landing hour."""
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({f: rng.uniform(0, 10, n) for f in FEATURES})
    df["sector_idx"] = rng.integers(0, 8, n).astype(float)
    df["runway_idx"] = rng.integers(0, 2, n).astype(float)
    df["wake_heavy"] = (rng.uniform(size=n) < 0.1).astype(float)
    df["asma100_entry_ts"] = T0 + np.arange(n) * 900.0
    df["asma100_add_min"] = 0.5 * df["inbound_100nm"] + rng.gamma(1.5, 0.6, n)
    df["asma100_min"] = 25.0 + df["asma100_add_min"]
    df["landing_ts"] = df["asma100_entry_ts"] + df["asma100_min"] * 60
    airline = rng.choice(["IGO", "AIC", "UAE"], n, p=[0.7, 0.2, 0.1])
    df["callsign"] = [f"{a}{i % 900 + 100}" for i, a in enumerate(airline)]
    df["airline"] = airline
    df["typecode"] = np.where(airline == "UAE", "B77W", rng.choice(["A20N", "A21N"], n))
    df["flight_id"] = [f"f{i}" for i in range(n)]
    hour = ((df["landing_ts"] / 3600 + 5.5) % 24).to_numpy()
    turn = (np.select([airline == "UAE", airline == "AIC"], [120.0, 65.0], 55.0) + 25 * (hour < 6)
            + rng.gamma(2.0, 4.0, n))
    paired = rng.uniform(size=n) < np.where(hour >= 21, 0.5, 0.95)
    pairs = pd.DataFrame({"flight_id": df["flight_id"], "takeoff_ts": np.where(paired, df["landing_ts"] + turn * 60, np.nan),
                          "turnaround_min": np.where(paired, turn, np.nan), "paired": paired, "dep_callsign": None})
    return df, pairs


def test_forecast_beats_the_median_per_airline_and_type():
    data, pairs = turn_data()
    cutoff = float(np.quantile(data["asma100_entry_ts"], 0.75))
    test_pred = data.loc[data["asma100_entry_ts"] >= cutoff, "asma100_add_min"].to_numpy() + 0.3
    metrics, split, final = evaluate_and_fit(data, pairs, FEATURES, cutoff, test_pred, "Asia/Kolkata")
    t = metrics["turnaround"]
    assert t["model_mae_min"] < t["baseline_mae_min"]          # the hour effect is beyond the baseline
    assert metrics["n_test_turns"] > 400
    assert metrics["next_takeoff_from_100nm"]["model_mae_min"] < metrics["next_takeoff_from_100nm"]["baseline_mae_min"]
    assert metrics["departs_within_6h"]["auc"] > 0.6
    assert "ablation_recent_medians" in metrics and metrics["ablation_recent_medians"]["used"] is False
    assert {r["airline"] for r in metrics["by_airline"]} >= {"IGO"}
    assert split["features"] == final["features"] == TURN_FEATURES
    assert final["vocab"]["airlines"] == ["AIC", "IGO", "UAE"]


def test_too_few_turnarounds_are_skipped():
    data, pairs = turn_data(n=300)
    pairs["paired"] = False
    pairs["takeoff_ts"] = pairs["turnaround_min"] = np.nan
    metrics, split, final = evaluate_and_fit(data, pairs, FEATURES, float(data["asma100_entry_ts"].median()),
                                             np.zeros(150), "Asia/Kolkata")
    assert "skipped" in metrics and split is None and final is None


def store_with_departures():
    """The rolling-evaluation store, with tail numbers, types and a take-off ~70 min after most landings."""
    store = synthetic_store()
    fl = store.tables["flights"]
    rng = np.random.default_rng(5)
    fl["icao"] = [f"8{i:05x}" for i in range(len(fl))]
    fl["typecode"] = rng.choice(["A20N", "A21N"], len(fl))
    turn = 55 + rng.gamma(2.0, 6.0, len(fl))
    keep = rng.uniform(size=len(fl)) < 0.85
    dep = pd.DataFrame({"flight_id": [f"d{i}" for i in np.flatnonzero(keep)], "icao": fl["icao"][keep].to_numpy(),
                        "callsign": fl["callsign"][keep].to_numpy(), "airline": "IGO", "kind": "departure",
                        "typecode": fl["typecode"][keep].to_numpy(),
                        "takeoff_ts": (fl["landing_ts"] + turn * 60)[keep].to_numpy(), "landing_ts": np.nan})
    store.tables["flights"] = pd.concat([fl, dep], ignore_index=True)
    return store


@pytest.fixture(scope="module")
def trained(cfg, tmp_path_factory):
    d = tmp_path_factory.mktemp("turn-model")
    (d / "asma_reference.json").write_text(json.dumps({"100": {"ring_nm": 100, "q": 0.2, "min_n": 8,
                                                                "levels": {"all": {"all": 1500.0}}}}))
    metrics = train(store_with_departures(), cfg, d)
    return d, metrics


def test_train_writes_turnaround_metrics_and_spot_check(trained):
    d, metrics = trained
    saved = json.loads((d / "metrics.json").read_text())["turnaround"]
    assert saved == metrics["turnaround"]
    assert 0.8 < saved["pairing"]["pairing_rate"] < 0.9
    assert saved["turnaround"]["model_mae_min"] > 0 and saved["turnaround"]["baseline_mae_min"] > 0
    sc = pd.read_csv(d / "turnaround_spot_check.csv")
    assert len(sc) == 50 and {"arrival_callsign", "departure_callsign", "turnaround_min", "ok"} <= set(sc.columns)
    bundle = joblib.load(d / "asma_model.joblib")
    assert bundle["turnaround"]["features"] == TURN_FEATURES
    assert {"callsign", "asma100_entry_ts", "unimpeded_s"} <= set(pd.read_parquet(d / "test_features.parquet").columns)


def test_predictor_forecasts_the_next_take_off(trained):
    d, _ = trained
    pred = Predictor(d / "asma_model.joblib")
    t = pred.predict_turnaround(3.0, START + 86400, 1500.0, "IGO123", "A20N", 0.0, "Asia/Kolkata")
    assert t["eta_ts"] == pytest.approx(START + 86400 + 1500 + 180)
    assert 40 < t["turn_min"] < 120 and 0 <= t["depart_prob"] <= 1
    assert t["next_takeoff_ts"] == pytest.approx(t["eta_ts"] + t["turn_min"] * 60, abs=6)
    assert pred.predict_turnaround(3.0, START, None, "IGO123", "A20N", 0.0, "Asia/Kolkata") is None
    # a bundle from before the turnaround forecast
    old = joblib.load(d / "asma_model.joblib")
    old.pop("turnaround")
    joblib.dump(old, d / "old.joblib")
    assert Predictor(d / "old.joblib").predict_turnaround(3.0, START, 1500.0, "IGO1", None, 0.0, "Asia/Kolkata") is None


def test_stream_and_hub_forecast_and_score_the_turnaround(cfg, tmp_path, trained):
    """The stream processor publishes the next take-off with the arrival forecast; the hub scores it when the
    same airframe's departure closes."""
    from holdingpattern.processing.stream import StreamProcessor
    from holdingpattern.storage.duck import DuckDBStore
    from holdingpattern.web.hub import LiveHub

    d, _ = trained
    pred = Predictor(d / "asma_model.joblib")
    store, bus = DuckDBStore(tmp_path / "s.duckdb"), MemoryBus()
    refs = {100: {"ring_nm": 100, "levels": {"all": {"all": 1500.0}}}}
    proc = StreamProcessor(cfg, store, bus=bus, predictor=pred, asma_refs=refs)
    # straight in on the runway 07 centreline from 110 NM, crossing 100 NM while descending, landing, then
    # taking off again after a 70 minute turnaround
    lead_s = 80 * 3600 / 250                                   # 110 NM -> 30 NM at 250 kt
    lead, (_, _, _, _, t_lead) = fly(*_west(cfg, 110), 20000, 71.0, [{"dur": lead_s, "gs": 250, "vs": -540}],
                                     t0=T0, icao="800001", callsign="IGO101")
    arr, t_end = landing(cfg, t_lead, "800001", "IGO101")
    dep = departure(cfg, t_end + 70 * 60, "800001", "IGO102")
    rows = pd.concat([lead, arr, dep], ignore_index=True)
    rows = rows.astype(object).where(rows.notna(), None).to_dict("records")
    for i in range(0, len(rows), 5):
        proc.on_positions(rows[i:i + 5])
        proc.tick()
    proc.tick(rows[-1]["ts"] + 4000)
    proc.flush()
    msgs = bus.poll_batch()
    fc = [m for m in msgs if m.get("type") == "prediction"]
    assert len(fc) == 1 and fc[0]["pred_next_takeoff_ts"] > fc[0]["pred_eta_ts"] > fc[0]["ts"]
    assert 0 <= fc[0]["pred_depart_prob"] <= 1
    stored = store.read("predictions")
    assert stored.loc[0, "pred_turn_min"] == pytest.approx(fc[0]["pred_turn_min"])

    # the hub turns the bus messages into feed items: forecast, landing score, then the take-off
    hub = LiveHub.__new__(LiveHub)
    hub.bus, hub.ac, hub.preds, hub.pred_by_icao, hub.holds, hub.feed, hub.state = MemoryBus(), {}, {}, {}, {}, [], {}
    hub._emit = lambda item: hub.feed.append(item)
    for m in msgs:
        hub.bus.publish("events", m.get("icao") or "x", m)
    hub._drain_bus()
    upd = [f for f in hub.feed if f["kind"] == "prediction_update"]
    assert upd[0]["land"] is not None and upd[0]["dep_act"] is None
    assert upd[-1]["dep_act"] is not None and upd[-1]["dep_act"] > upd[-1]["land"]
    assert upd[-1]["dep"] == pytest.approx(fc[0]["pred_next_takeoff_ts"], abs=1)


def _west(cfg, nm):
    from holdingpattern.geo import destination

    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == "07")
    lat, lon = destination(rw["lat"], rw["lon"], 251.0, nm * 1.852)
    return float(lat), float(lon)


def test_fit_turnaround_needs_both_outcomes_for_the_classifier():
    data, pairs = turn_data(n=800)
    frame = data.merge(pairs, on="flight_id")
    frame["al"] = frame["callsign"].map(airline_code)
    vocab = vocabulary(frame)
    x = pd.DataFrame([turn_features(a, e, c, t, w, vocab, "Asia/Kolkata") for a, e, c, t, w in
                      zip(frame["asma100_add_min"], frame["landing_ts"], frame["callsign"], frame["typecode"],
                          frame["wake_heavy"])])
    frame = pd.concat([frame.drop(columns=["wake_heavy"]), x], axis=1)
    assert fit_turnaround(frame, TURN_FEATURES, vocab)["classifier"] is not None
    frame["paired"], frame["turnaround_min"] = True, frame["turnaround_min"].fillna(60.0)
    assert fit_turnaround(frame, TURN_FEATURES, vocab)["classifier"] is None
