"""Train the arrival-delay models with an honest time-based split.

Target: additional ASMA time (minutes beyond the unimpeded transit from 100 NM to touchdown),
predicted when the aircraft enters the 100 NM ring. A second model gives the probability
that the arrival will hold. Baselines: the training median, and the training median per local hour
(medians are the best constant predictions under absolute error, so the baselines are not straw men).
Metrics come from the held-out final 25% of the period; the saved model is then refit on all data.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.metrics import mean_absolute_error, mean_squared_error, roc_auc_score

from .features import CATEGORICAL, FEATURES, build_training_frame

log = logging.getLogger(__name__)


def _cat_index(features: list[str]) -> list[int]:
    return [features.index(c) for c in CATEGORICAL if c in features]


def _regressor(features: list[str]) -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        loss="absolute_error", learning_rate=0.05, max_iter=500, max_leaf_nodes=15, min_samples_leaf=40,
        l2_regularization=1.0, categorical_features=_cat_index(features) or None, early_stopping=True,
        validation_fraction=0.15, n_iter_no_change=25, random_state=7,
    )


def _classifier(features: list[str]) -> HistGradientBoostingClassifier:
    return HistGradientBoostingClassifier(
        learning_rate=0.05, max_iter=300, max_leaf_nodes=15, min_samples_leaf=40, l2_regularization=1.0,
        categorical_features=_cat_index(features) or None, class_weight="balanced", early_stopping=True,
        validation_fraction=0.15, n_iter_no_change=25, random_state=7,
    )


def _hour(ts: pd.Series, tz: str) -> pd.Series:
    return pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(tz).dt.hour


def train(store, cfg, out_dir: str | Path, test_fraction: float = 0.25) -> dict:
    flights = store.read("flights")
    events = store.read("events")
    metar = store.read("metar")
    data = build_training_frame(flights, events, metar if not metar.empty else None, cfg)
    data = data[data["asma100_add_min"].notna()].sort_values("asma100_entry_ts").reset_index(drop=True)
    if len(data) < 200:
        raise ValueError(f"only {len(data)} usable arrivals; backfill more days before training")

    # features that never have a value (e.g. weather before METARs are loaded) are left out
    features = [f for f in FEATURES if data[f].notna().any()]
    cutoff = float(np.quantile(data["asma100_entry_ts"], 1 - test_fraction))
    train_df, test_df = data[data["asma100_entry_ts"] < cutoff], data[data["asma100_entry_ts"] >= cutoff]
    tz = cfg["airport"]["timezone"]
    y_tr, y_te = train_df["asma100_add_min"], test_df["asma100_add_min"]

    # baselines: medians, the best constant predictions under absolute error
    mean_pred = np.full(len(test_df), y_tr.median())
    hour_medians = y_tr.groupby(_hour(train_df["asma100_entry_ts"], tz)).median()
    hour_pred = _hour(test_df["asma100_entry_ts"], tz).map(hour_medians).fillna(y_tr.median()).to_numpy()

    reg = _regressor(features).fit(train_df[features], y_tr)
    model_pred = reg.predict(test_df[features])

    def scores(pred):
        return {"mae_min": round(float(mean_absolute_error(y_te, pred)), 3),
                "rmse_min": round(float(np.sqrt(mean_squared_error(y_te, pred))), 3)}

    metrics: dict = {
        "trained_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "target": "additional ASMA time from 100 NM (minutes)",
        "n_train": int(len(train_df)), "n_test": int(len(test_df)),
        "train_period": [pd.Timestamp(train_df["asma100_entry_ts"].min(), unit="s").isoformat(),
                         pd.Timestamp(train_df["asma100_entry_ts"].max(), unit="s").isoformat()],
        "test_period": [pd.Timestamp(test_df["asma100_entry_ts"].min(), unit="s").isoformat(),
                        pd.Timestamp(test_df["asma100_entry_ts"].max(), unit="s").isoformat()],
        "weather_features": bool(not metar.empty),
        "features": features,
        "baseline_median": scores(mean_pred), "baseline_hour_of_day": scores(hour_pred), "model": scores(model_pred),
    }
    best_base = min(metrics["baseline_median"]["mae_min"], metrics["baseline_hour_of_day"]["mae_min"])
    metrics["mae_improvement_vs_best_baseline_pct"] = round(100 * (1 - metrics["model"]["mae_min"] / best_base), 1)

    imp = permutation_importance(reg, test_df[features], y_te, n_repeats=5, random_state=7,
                                 scoring="neg_mean_absolute_error")
    order = np.argsort(-imp.importances_mean)
    metrics["feature_importance"] = [
        {"feature": features[i], "mae_increase_min": round(float(imp.importances_mean[i]), 3)}
        for i in order if imp.importances_mean[i] > 0
    ][:10]

    clf = None
    positives = int(data["held"].sum())
    metrics["holds_in_data"] = positives
    if positives >= 20 and test_df["held"].nunique() == 2 and train_df["held"].nunique() == 2:
        clf_eval = _classifier(features).fit(train_df[features], train_df["held"])
        proba = clf_eval.predict_proba(test_df[features])[:, 1]
        metrics["hold_classifier"] = {"roc_auc": round(float(roc_auc_score(test_df["held"], proba)), 3),
                                      "test_positives": int(test_df["held"].sum())}
        clf = _classifier(features).fit(data[features], data["held"])
    else:
        metrics["hold_classifier"] = {"skipped": f"too few holding arrivals ({positives}) for a reliable classifier"}

    final_reg = _regressor(features).fit(data[features], data["asma100_add_min"])
    version = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # the train-split model too, so the live path can be scored out of sample (hp replay over the test days)
    (out / "eval").mkdir(exist_ok=True)
    clf_split = None
    if clf is not None:
        clf_split = _classifier(features).fit(train_df[features], train_df["held"])
    joblib.dump({"regressor": reg, "classifier": clf_split, "features": features, "version": version + "-split"},
                out / "eval" / "asma_model.joblib")
    if (out / "asma_reference.json").exists():
        (out / "eval" / "asma_reference.json").write_text((out / "asma_reference.json").read_text())
    joblib.dump({"regressor": final_reg, "classifier": clf, "features": features, "version": version}, out / "asma_model.joblib")
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2))
    test_out = test_df[["flight_id", "callsign", "asma100_entry_ts", "asma100_add_min"]].copy()
    test_out["pred_model"] = model_pred
    test_out["pred_hour_baseline"] = hour_pred
    test_out.to_csv(out / "test_predictions.csv", index=False)
    log.info("model %s: %s", version, metrics["model"])
    return metrics
