"""Train the arrival forecast with an honest time-based evaluation.

Target: additional ASMA time (minutes beyond the unimpeded transit from 100 NM to touchdown),
predicted when the aircraft enters the 100 NM ring. One forecast is a median with an 80% range
(quantile models), the chance of holding, the expected holding minutes, fuel and CO2, and the top
reasons from a LightGBM twin (see :mod:`.models`).

Baselines: the training median, and the training median per local hour (medians are the best
constant predictions under absolute error, so the baselines are not straw men).

Metrics come from the held-out final 25% of the period, and from a rolling-origin evaluation over the
last four weeks (train on everything before each week, test on that week), with an ablation without
the weather features and errors split by wet and dry weather. The saved models are then refit on all data.

The same run pairs every landing with the airframe's next take-off and trains the turnaround forecast
(see :mod:`.turnaround`), stored in the bundle under ``turnaround``.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.inspection import permutation_importance
from sklearn.metrics import brier_score_loss, mean_absolute_error, mean_pinball_loss, mean_squared_error, roc_auc_score

from . import turnaround as turn
from .features import FEATURES, WEATHER_FEATURES, build_training_frame
from .models import (
    LgbmEstimator, fit_bundle, lgbm_contributions, lgbm_predict, lightgbm_available, load_lgbm, predict_frame, regressor,
)

log = logging.getLogger(__name__)

MAIN_HGB, MAIN_LGBM = "hist_gradient_boosting", "lightgbm"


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


def data_start_ts(cfg) -> float | None:
    """``model.data_start`` (a local date, YYYY-MM-DD) as epoch seconds at local midnight, or None when unset."""
    start = (cfg.get("model") or {}).get("data_start")
    if not start:
        return None
    return pd.Timestamp(str(start), tz=cfg["airport"]["timezone"]).timestamp()


def _iso(ts: float) -> str:
    return pd.Timestamp(ts, unit="s").isoformat()


def range_scores(y, p10, p50, p90) -> dict:
    """Coverage of the p10-p90 range (target 75-85%) and pinball losses."""
    y = np.asarray(y, float)
    return {
        "coverage_p10_p90": round(float(np.mean((y >= p10) & (y <= p90))), 3),
        "coverage_target": [0.75, 0.85],
        "below_p10": round(float(np.mean(y < p10)), 3), "above_p90": round(float(np.mean(y > p90)), 3),
        "mean_width_min": round(float(np.mean(np.asarray(p90) - np.asarray(p10))), 2),
        "pinball_p10": round(float(mean_pinball_loss(y, p10, alpha=0.1)), 3),
        "pinball_p50": round(float(mean_pinball_loss(y, p50, alpha=0.5)), 3),
        "pinball_p90": round(float(mean_pinball_loss(y, p90, alpha=0.9)), 3),
    }


def calibration_table(held, prob, bins: int = 10) -> list[dict]:
    """10 equal-width probability bins: forecast chance against how often those arrivals really held."""
    held, prob = np.asarray(held, float), np.asarray(prob, float)
    idx = np.minimum((prob * bins).astype(int), bins - 1)
    out = []
    for b in range(bins):
        m = idx == b
        if m.any():
            out.append({"bin": [b / bins, (b + 1) / bins], "n": int(m.sum()),
                        "mean_forecast": round(float(prob[m].mean()), 3), "observed": round(float(held[m].mean()), 3)})
    return out


def hold_scores(held, prob, base_rate: float) -> dict:
    """AUC, Brier score against always forecasting the training hold rate, and the calibration table."""
    held = np.asarray(held, int)
    out: dict = {"test_positives": int(held.sum()), "n": int(len(held))}
    if len(np.unique(held)) == 2:
        out["roc_auc"] = round(float(roc_auc_score(held, prob)), 3)
    out["brier"] = round(float(brier_score_loss(held, prob)), 4)
    out["brier_base_rate"] = round(float(brier_score_loss(held, np.full(len(held), base_rate))), 4)
    out["brier_skill"] = round(1 - out["brier"] / out["brier_base_rate"], 3) if out["brier_base_rate"] > 0 else None
    out["calibration"] = calibration_table(held, prob)
    return out


def rolling_weeks(entry_ts: pd.Series, tz: str, n_weeks: int = 4) -> list[tuple[float, float]]:
    """The last ``n_weeks`` 7-day windows (local midnight to local midnight), oldest first.

    The final window ends at the local midnight after the last arrival, so the newest
    week always holds the newest data.
    """
    last = pd.Timestamp(float(entry_ts.max()), unit="s", tz="UTC").tz_convert(tz)
    end = last.normalize() + pd.Timedelta(days=1)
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


def _typecodes(df: pd.DataFrame):
    return df["typecode"].tolist() if "typecode" in df else None


def rolling_evaluation(data: pd.DataFrame, features: list[str], tz: str, n_weeks: int = 4,
                       min_train: int = 500, weather_features: list[str] | None = None,
                       with_lightgbm: bool | None = None) -> dict:
    """Rolling-origin evaluation: for each of the last ``n_weeks`` weeks, train every model on the
    arrivals before the week and test on the week.

    The median model is compared with both baselines refit on the same training rows. The 80% range,
    the hold chance and (when installed) the LightGBM twin are scored on the same weeks. When
    ``weather_features`` is given, an ablation model without them is trained on the same rows, and
    the pooled test errors are split by weather in the latest METAR (wet: rain or thunderstorm; dry; unknown).
    """
    with_lightgbm = lightgbm_available() if with_lightgbm is None else with_lightgbm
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
        y_te = test_df["asma100_add_min"]
        median_pred, hour_pred = _baseline_preds(train_df, test_df, tz)
        bundle = fit_bundle(train_df, features, "rolling", with_explainer=with_lightgbm)
        pred = predict_frame(bundle, test_df, _typecodes(test_df))
        model_pred = pred["p50"].to_numpy()
        week.update({"model_mae_min": _mae(y_te, model_pred), "baseline_median_mae_min": _mae(y_te, median_pred),
                     "baseline_hour_of_day_mae_min": _mae(y_te, hour_pred)})
        week["improvement_vs_best_baseline_pct"] = _improvement(
            week["model_mae_min"], week["baseline_median_mae_min"], week["baseline_hour_of_day_mae_min"])
        week["coverage_p10_p90"] = round(float(np.mean((y_te >= pred["p10"]) & (y_te <= pred["p90"]))), 3)
        part = pd.DataFrame({"y": y_te.to_numpy(), "model": model_pred, "median": median_pred, "hour": hour_pred,
                             "p10": pred["p10"].to_numpy(), "p90": pred["p90"].to_numpy(),
                             "weather": _weather_class(test_df).to_numpy()
                             if {"has_rain", "has_ts"} <= set(test_df) else "unknown"})
        if bundle.get("explainer") is not None:
            lg = lgbm_predict(bundle["explainer"], test_df, features)
            week["lightgbm_mae_min"] = _mae(y_te, lg)
            part["lightgbm"] = lg
        if weather:
            no_wx_pred = regressor(no_wx).fit(train_df[no_wx], train_df["asma100_add_min"]).predict(test_df[no_wx])
            week["model_without_weather_mae_min"] = _mae(y_te, no_wx_pred)
            part["no_weather"] = no_wx_pred
        week["test_holds"] = int(test_df["held"].sum())
        if bundle.get("classifier") is not None:
            proba = pred["hold_prob"].to_numpy()
            if test_df["held"].nunique() == 2:
                week["hold_roc_auc"] = round(float(roc_auc_score(test_df["held"], proba)), 3)
            part["held"], part["hold_prob"] = test_df["held"].to_numpy(), proba
            part["base_rate"] = float(train_df["held"].mean())
            part["hold_min"], part["exp_hold_min"] = test_df["hold_min"].to_numpy(), pred["exp_hold_min"].to_numpy()
            part["base_hold_min"] = float(train_df["hold_min"].mean())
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
    if "lightgbm" in p:
        summary["lightgbm_mae_min"] = _mae(p["y"], p["lightgbm"])
    out["summary"] = summary
    out["forecast_range"] = range_scores(p["y"], p["p10"], p["model"], p["p90"])
    if "held" in p and p["held"].notna().any():
        q = p[p["held"].notna()]
        hs = hold_scores(q["held"].astype(int), q["hold_prob"], float(np.average(q["base_rate"])))
        if "roc_auc" in hs:
            summary["hold_roc_auc"] = hs["roc_auc"]
        summary["test_holds"] = hs["test_positives"]
        out["hold"] = hs
        out["hold_minutes"] = {
            "mae_min": _mae(q["hold_min"], q["exp_hold_min"]),
            "baseline_mean_mae_min": _mae(q["hold_min"], q["base_hold_min"]),
            "mean_actual_min": round(float(q["hold_min"].mean()), 3),
            "mean_expected_min": round(float(q["exp_hold_min"].mean()), 3),
        }

    if weather:
        ab = {"features_removed": weather,
              "model_with_weather_mae_min": _mae(p["y"], p["model"]),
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


def _choose_main(metrics: dict) -> str:
    """The regressor with the lower rolling MAE (the single split when there is no rolling result)."""
    s = metrics.get("rolling", {}).get("summary") or {}
    if "lightgbm_mae_min" in s:
        return MAIN_LGBM if s["lightgbm_mae_min"] < s["model_mae_min"] else MAIN_HGB
    r = metrics.get("regressors", {})
    if MAIN_LGBM in r and r[MAIN_LGBM]["mae_min"] < r[MAIN_HGB]["mae_min"]:
        return MAIN_LGBM
    return MAIN_HGB


def train(store, cfg, out_dir: str | Path, test_fraction: float = 0.25, rolling_weeks_n: int = 4) -> dict:
    flights = store.read("flights")
    events = store.read("events")
    metar = store.read("metar")
    data = build_training_frame(flights, events, metar if not metar.empty else None, cfg)
    data = data[data["asma100_add_min"].notna()].sort_values("asma100_entry_ts").reset_index(drop=True)
    # arrivals before model.data_start are left out, e.g. days when the receivers missed low-level traffic near the
    # airport: landings and take-offs go undetected there, so the traffic counts the features rely on are wrong.
    # The flights still count as earlier traffic for the first arrivals after the start.
    t_start = data_start_ts(cfg)
    if t_start is not None:
        data = data[data["asma100_entry_ts"] >= t_start].reset_index(drop=True)
    if len(data) < 200:
        raise ValueError(f"only {len(data)} usable arrivals; backfill more days before training")

    # features that never have a value (e.g. weather before METARs are loaded) are left out
    features = [f for f in FEATURES if data[f].notna().any()]
    cutoff = float(np.quantile(data["asma100_entry_ts"], 1 - test_fraction))
    train_df, test_df = data[data["asma100_entry_ts"] < cutoff], data[data["asma100_entry_ts"] >= cutoff]
    tz = cfg["airport"]["timezone"]
    y_te = test_df["asma100_add_min"]
    runways = [str(r["ident"]) for r in cfg["airport"]["runways"]]
    version = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")

    # baselines: medians, the best constant predictions under absolute error
    mean_pred, hour_pred = _baseline_preds(train_df, test_df, tz)

    def scores(pred):
        return {"mae_min": round(float(mean_absolute_error(y_te, pred)), 3),
                "rmse_min": round(float(np.sqrt(mean_squared_error(y_te, pred))), 3)}

    split = fit_bundle(train_df, features, version + "-split")
    split["runways"] = runways
    split_pred = predict_frame(split, test_df, _typecodes(test_df))
    hgb_pred = split_pred["p50"].to_numpy()

    metrics: dict = {
        "trained_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "target": "additional ASMA time from 100 NM (minutes)",
        "n_train": int(len(train_df)), "n_test": int(len(test_df)),
        "train_period": [_iso(train_df["asma100_entry_ts"].min()), _iso(train_df["asma100_entry_ts"].max())],
        "test_period": [_iso(test_df["asma100_entry_ts"].min()), _iso(test_df["asma100_entry_ts"].max())],
        "weather_features": bool(set(WEATHER_FEATURES) & set(features)),
        # share of arrivals with a METAR no older than 3 hours at the 100 NM crossing
        "metar_coverage": round(float(data["wind_kt"].notna().mean() if "wind_kt" in data else 0.0), 3),
        "data_period": [_iso(data["asma100_entry_ts"].min()), _iso(data["asma100_entry_ts"].max())],
        "data_start": (cfg.get("model") or {}).get("data_start"),
        "n_arrivals": int(len(data)),
        "features": features,
        "baseline_median": scores(mean_pred), "baseline_hour_of_day": scores(hour_pred),
        "regressors": {MAIN_HGB: scores(hgb_pred)},
    }
    lgbm_pred = None
    if split.get("explainer") is not None:
        lgbm_pred = lgbm_predict(split["explainer"], test_df, features)
        metrics["regressors"][MAIN_LGBM] = scores(lgbm_pred)
        contrib = lgbm_contributions(split["explainer"], test_df, features)
        metrics["explanations"] = {
            "method": "LightGBM twin, SHAP contributions (pred_contrib); time of day = hour sine + cosine",
            "max_additivity_error": float(np.max(np.abs(contrib.sum(axis=1) - lgbm_pred))),
            "base_value_min": round(float(contrib[0, -1]), 3),
        }
    else:
        metrics["explanations"] = {"skipped": "lightgbm is not installed (pip install lightgbm)"}

    metrics["rolling"] = rolling_evaluation(data, features, tz, n_weeks=rolling_weeks_n,
                                            weather_features=WEATHER_FEATURES)
    main = _choose_main(metrics)
    metrics["main_regressor"] = main
    model_pred = lgbm_pred if main == MAIN_LGBM else hgb_pred
    metrics["model"] = scores(model_pred)
    metrics["mae_improvement_vs_best_baseline_pct"] = _improvement(
        metrics["model"]["mae_min"], metrics["baseline_median"]["mae_min"], metrics["baseline_hour_of_day"]["mae_min"])

    p10, p90 = np.minimum(split_pred["p10"], model_pred), np.maximum(split_pred["p90"], model_pred)
    metrics["forecast_range"] = range_scores(y_te, p10, model_pred, p90) | {
        "method": "quantile models (p10, p90), widened by conformalised quantile regression on the newest 15% "
                  "of the training rows", "range_adjust_min": split["range_adjust_min"]}

    est = LgbmEstimator(split["explainer"], features) if main == MAIN_LGBM else split["regressor"]
    imp = permutation_importance(est, test_df[features].astype(float), y_te, n_repeats=5, random_state=7,
                                 scoring="neg_mean_absolute_error")
    order = np.argsort(-imp.importances_mean)
    metrics["feature_importance"] = [
        {"feature": features[i], "mae_increase_min": round(float(imp.importances_mean[i]), 3)}
        for i in order if imp.importances_mean[i] > 0
    ][:10]

    positives = int(data["held"].sum())
    metrics["holds_in_data"] = positives
    if split.get("classifier") is not None and test_df["held"].nunique() == 2:
        hs = hold_scores(test_df["held"], split_pred["hold_prob"], float(train_df["held"].mean()))
        metrics["hold_classifier"] = hs | {"weighting": "none, so the probability is calibrated"}
        metrics["hold_minutes"] = {
            "n_train_holds": int(train_df["held"].sum()),
            "mae_min": _mae(test_df["hold_min"], split_pred["exp_hold_min"]),
            "baseline_mean_mae_min": _mae(test_df["hold_min"], np.full(len(test_df), train_df["hold_min"].mean())),
            "mean_actual_min": round(float(test_df["hold_min"].mean()), 3),
            "mean_expected_min": round(float(split_pred["exp_hold_min"].mean()), 3),
        }
    else:
        metrics["hold_classifier"] = {"skipped": f"too few holding arrivals ({positives}) for a reliable classifier"}

    final = fit_bundle(data, features, version)
    final["runways"] = runways
    split["main"] = final["main"] = main
    metrics["fuel"] = {k: v for k, v in final["fuel"].items()} | {
        "method": "measured holding fuel flow per type (OpenAP over real hold tracks) when a type has 5+ holds, "
                  "else OpenAP level holding (10,000 ft, 220 kt) scaled to the measured holds; CO2 = 3.16 x fuel"}

    pairs = turn.pair_turnarounds(flights)
    if t_start is not None:
        pairs = pairs[pairs["landing_ts"] >= t_start].reset_index(drop=True)
    metrics["turnaround"], split["turnaround"], final["turnaround"] = turn.evaluate_and_fit(
        data, pairs, features, cutoff, model_pred, tz)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # 50 random pairs with local times, for checking the pairing by hand (fill in the ok column)
    turn.spot_check(pairs, tz).to_csv(out / "turnaround_spot_check.csv", index=False)
    # the train-split bundle too, so the live path can be scored out of sample (hp replay over the test days)
    (out / "eval").mkdir(exist_ok=True)
    joblib.dump(split, out / "eval" / "asma_model.joblib")
    if (out / "asma_reference.json").exists():
        (out / "eval" / "asma_reference.json").write_text((out / "asma_reference.json").read_text())
    joblib.dump(final, out / "asma_model.joblib")
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2))
    test_out = test_df[["flight_id", "callsign", "asma100_entry_ts", "asma100_add_min"]].copy()
    test_out["pred_model"] = model_pred
    test_out["pred_p10"] = p10
    test_out["pred_p90"] = p90
    test_out["pred_hold_prob"] = split_pred["hold_prob"].to_numpy()
    test_out["pred_hour_baseline"] = hour_pred
    test_out.to_csv(out / "test_predictions.csv", index=False)
    # the test arrivals' inputs, so `hp export-model` can check the browser model without the database
    # (and what the turnaround forecast needs besides the delay forecast)
    check = test_df[features + ["typecode", "callsign", "asma100_entry_ts"]].reset_index(drop=True)
    check["unimpeded_s"] = ((test_df["asma100_min"] - test_df["asma100_add_min"]) * 60.0).to_numpy()
    check.to_parquet(out / "test_features.parquet", index=False)
    log.info("model %s (%s): %s", version, main, metrics["model"])
    return metrics
