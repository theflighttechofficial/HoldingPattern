"""Train the arrival-delay models with an honest time-based split.

Target: additional ASMA time (minutes beyond the unimpeded transit from 100 NM to touchdown),
predicted when the aircraft enters the 100 NM ring. A second model gives the probability
that the arrival will hold. Baselines: the training median, and the training median per local hour
(medians are the best constant predictions under absolute error, so the baselines are not straw men).
Metrics come from the held-out final 25% of the period, and from a rolling-origin evaluation over the
last four weeks (train on everything before each week, test on that week), with an ablation without
the weather features and errors split by wet and dry weather. The saved model is then refit on all data.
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

from .features import CATEGORICAL, FEATURES, WEATHER_FEATURES, build_training_frame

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


def _baseline_preds(train_df: pd.DataFrame, test_df: pd.DataFrame, tz: str) -> tuple[np.ndarray, np.ndarray]:
    """(training median, training median per local hour) for every test row."""
    y_tr = train_df["asma100_add_min"]
    median_pred = np.full(len(test_df), y_tr.median())
    hour_medians = y_tr.groupby(_hour(train_df["asma100_entry_ts"], tz)).median()
    hour_pred = _hour(test_df["asma100_entry_ts"], tz).map(hour_medians).fillna(y_tr.median()).to_numpy()
    return median_pred, hour_pred


def _mae(y, pred) -> float:
    return round(float(mean_absolute_error(y, pred)), 3)


def _improvement(model_mae: float, *baseline_maes: float) -> float:
    return round(100 * (1 - model_mae / min(baseline_maes)), 1)


def _iso(ts: float) -> str:
    return pd.Timestamp(ts, unit="s").isoformat()


def rolling_weeks(entry_ts: pd.Series, tz: str, n_weeks: int = 4) -> list[tuple[float, float]]:
    """The last ``n_weeks`` 7-day windows (local midnight to local midnight), oldest first.

    The final window ends at the local midnight after the last arrival, so the newest
    week always holds the newest data.
    """
    last = pd.Timestamp(float(entry_ts.max()), unit="s", tz="UTC").tz_convert(tz)
    end = (last.normalize() + pd.Timedelta(days=1))
    weeks = []
    for k in range(n_weeks, 0, -1):
        a, b = end - pd.Timedelta(days=7 * k), end - pd.Timedelta(days=7 * (k - 1))
        weeks.append((a.timestamp(), b.timestamp()))
    return weeks


def _weather_class(df: pd.DataFrame) -> pd.Series:
    """'wet' (rain or thunderstorm in the latest METAR), 'dry', or 'unknown' (no METAR within 3 h)."""
    known = df["has_rain"].notna() | df["has_ts"].notna()
    wet = (df["has_rain"].fillna(0) > 0) | (df["has_ts"].fillna(0) > 0)
    return pd.Series(np.where(~known, "unknown", np.where(wet, "wet", "dry")), index=df.index)


def rolling_evaluation(data: pd.DataFrame, features: list[str], tz: str, n_weeks: int = 4,
                       min_train: int = 500, weather_features: list[str] | None = None) -> dict:
    """Rolling-origin evaluation: for each of the last ``n_weeks`` weeks, train on everything
    before the week and test on the week.

    The model is compared with both baselines refit on the same training rows. When
    ``weather_features`` is given, an ablation model without them is trained on the same
    rows, and the pooled test errors are split by weather in the latest METAR (wet: rain
    or thunderstorm; dry; unknown).
    """
    weather = [f for f in (weather_features or []) if f in features]
    no_wx = [f for f in features if f not in weather]
    weeks_out, pooled = [], []
    for a, b in rolling_weeks(data["asma100_entry_ts"], tz, n_weeks):
        train_df = data[data["asma100_entry_ts"] < a]
        test_df = data[(data["asma100_entry_ts"] >= a) & (data["asma100_entry_ts"] < b)]
        week = {"start": _iso(a), "end": _iso(b), "n_train": int(len(train_df)), "n_test": int(len(test_df))}
        if len(train_df) < min_train or len(test_df) == 0:
            week["skipped"] = f"needs at least {min_train} training and 1 test arrival"
            weeks_out.append(week)
            continue
        y_tr, y_te = train_df["asma100_add_min"], test_df["asma100_add_min"]
        median_pred, hour_pred = _baseline_preds(train_df, test_df, tz)
        model_pred = _regressor(features).fit(train_df[features], y_tr).predict(test_df[features])
        week.update({"model_mae_min": _mae(y_te, model_pred), "baseline_median_mae_min": _mae(y_te, median_pred),
                     "baseline_hour_of_day_mae_min": _mae(y_te, hour_pred)})
        week["improvement_vs_best_baseline_pct"] = _improvement(
            week["model_mae_min"], week["baseline_median_mae_min"], week["baseline_hour_of_day_mae_min"])
        part = pd.DataFrame({"y": y_te.to_numpy(), "model": model_pred, "median": median_pred, "hour": hour_pred,
                             "weather": _weather_class(test_df).to_numpy()
                             if {"has_rain", "has_ts"} <= set(test_df) else "unknown"})
        if weather:
            no_wx_pred = _regressor(no_wx).fit(train_df[no_wx], y_tr).predict(test_df[no_wx])
            week["model_without_weather_mae_min"] = _mae(y_te, no_wx_pred)
            part["no_weather"] = no_wx_pred
        week["test_holds"] = int(test_df["held"].sum())
        if test_df["held"].nunique() == 2 and train_df["held"].nunique() == 2:
            proba = _classifier(features).fit(train_df[features], train_df["held"]).predict_proba(test_df[features])[:, 1]
            week["hold_roc_auc"] = round(float(roc_auc_score(test_df["held"], proba)), 3)
            part["held"], part["hold_prob"] = test_df["held"].to_numpy(), proba
        weeks_out.append(week)
        pooled.append(part)

    out: dict = {"method": f"rolling origin: train on everything before each of the last {n_weeks} weeks, "
                           "test on that week", "weeks": weeks_out}
    if not pooled:
        return out
    p = pd.concat(pooled, ignore_index=True)
    scored = [w for w in weeks_out if "model_mae_min" in w]
    summary = {
        "weeks_scored": len(scored), "n_test": int(len(p)),
        # mean of the weekly MAEs (each week counts once) and the MAE over all test arrivals
        "mean_weekly_model_mae_min": round(float(np.mean([w["model_mae_min"] for w in scored])), 3),
        "model_mae_min": _mae(p["y"], p["model"]),
        "baseline_median_mae_min": _mae(p["y"], p["median"]),
        "baseline_hour_of_day_mae_min": _mae(p["y"], p["hour"]),
        "weeks_model_beats_best_baseline": sum(
            w["model_mae_min"] < min(w["baseline_median_mae_min"], w["baseline_hour_of_day_mae_min"]) for w in scored),
    }
    summary["improvement_vs_best_baseline_pct"] = _improvement(
        summary["model_mae_min"], summary["baseline_median_mae_min"], summary["baseline_hour_of_day_mae_min"])
    if "held" in p and p["held"].notna().any():
        q = p[p["held"].notna()]
        if q["held"].nunique() == 2:
            summary["hold_roc_auc"] = round(float(roc_auc_score(q["held"].astype(int), q["hold_prob"])), 3)
            summary["test_holds"] = int(q["held"].sum())
    out["summary"] = summary

    if weather:
        ab = {"features_removed": weather,
              "model_with_weather_mae_min": summary["model_mae_min"],
              "model_without_weather_mae_min": _mae(p["y"], p["no_weather"])}
        ab["weather_gain_min"] = round(ab["model_without_weather_mae_min"] - ab["model_with_weather_mae_min"], 3)
        out["ablation"] = ab
        by = {}
        for cls in ("wet", "dry", "unknown"):
            q = p[p["weather"] == cls]
            if q.empty:
                continue
            by[cls] = {"n": int(len(q)), "model_mae_min": _mae(q["y"], q["model"]),
                       "model_without_weather_mae_min": _mae(q["y"], q["no_weather"]),
                       "baseline_hour_of_day_mae_min": _mae(q["y"], q["hour"]),
                       "mean_actual_min": round(float(q["y"].mean()), 3)}
        out["by_weather"] = by
    return out


def train(store, cfg, out_dir: str | Path, test_fraction: float = 0.25, rolling_weeks_n: int = 4) -> dict:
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
    mean_pred, hour_pred = _baseline_preds(train_df, test_df, tz)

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
        "weather_features": bool(set(WEATHER_FEATURES) & set(features)),
        # share of arrivals with a METAR no older than 3 hours at the 100 NM crossing
        "metar_coverage": round(float(data["wind_kt"].notna().mean() if "wind_kt" in data else 0.0), 3),
        "data_period": [_iso(data["asma100_entry_ts"].min()), _iso(data["asma100_entry_ts"].max())],
        "n_arrivals": int(len(data)),
        "features": features,
        "baseline_median": scores(mean_pred), "baseline_hour_of_day": scores(hour_pred), "model": scores(model_pred),
    }
    metrics["mae_improvement_vs_best_baseline_pct"] = _improvement(
        metrics["model"]["mae_min"], metrics["baseline_median"]["mae_min"], metrics["baseline_hour_of_day"]["mae_min"])
    metrics["rolling"] = rolling_evaluation(data, features, tz, n_weeks=rolling_weeks_n,
                                            weather_features=WEATHER_FEATURES)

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
