"""The models behind one forecast, and how they are fitted and scored together.

A forecast at 100 NM is:

* ``p50``: extra minutes to the runway (median regressor, the main model);
* ``p10`` / ``p90``: an 80% range from two quantile regressors;
* ``hold_prob``: chance of holding (classifier, unweighted so the probability is calibrated);
* ``exp_hold_min``: expected holding minutes = hold_prob x E[hold minutes | it holds];
* ``exp_fuel_kg`` / ``exp_co2_kg``: expected holding fuel and CO2 for the aircraft type;
* ``reasons``: the top contributions of a LightGBM twin (SHAP values via ``pred_contrib``).

LightGBM is optional: without it the bundle has no explainer and forecasts carry no reasons.
"""

from __future__ import annotations

import inspect
import logging

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, RegressorMixin
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

from ..enrich.fuel import CO2_PER_KG_FUEL, holding_fuel_flow_kg_min
from .features import CATEGORICAL

log = logging.getLogger(__name__)

QUANTILES = (0.1, 0.9)
MIN_TYPE_HOLDS = 5          # holds of a type needed to use its own measured holding fuel flow


def _cat_index(features: list[str]) -> list[int]:
    return [features.index(c) for c in CATEGORICAL if c in features]


def regressor(features: list[str], loss: str = "absolute_error", quantile: float | None = None) -> HistGradientBoostingRegressor:
    kw = {"quantile": quantile} if loss == "quantile" else {}
    return HistGradientBoostingRegressor(
        loss=loss, learning_rate=0.05, max_iter=500, max_leaf_nodes=15, min_samples_leaf=40,
        l2_regularization=1.0, categorical_features=_cat_index(features) or None, early_stopping=True,
        validation_fraction=0.15, n_iter_no_change=25, random_state=7, **kw,
    )


def classifier(features: list[str]) -> HistGradientBoostingClassifier:
    # no class weighting: reweighting holds would inflate every probability, and the forecast
    # shows the probability itself ("62% chance of holding"), so it has to be calibrated
    return HistGradientBoostingClassifier(
        learning_rate=0.05, max_iter=300, max_leaf_nodes=15, min_samples_leaf=40, l2_regularization=1.0,
        categorical_features=_cat_index(features) or None, early_stopping=True,
        validation_fraction=0.15, n_iter_no_change=25, random_state=7,
    )


def hold_minutes_regressor(features: list[str], n: int) -> HistGradientBoostingRegressor:
    """Minutes of holding given that the arrival holds: few rows, so a small, mean-seeking model."""
    return HistGradientBoostingRegressor(
        loss="squared_error", learning_rate=0.05, max_iter=150, max_leaf_nodes=7,
        min_samples_leaf=max(5, min(20, n // 10)), l2_regularization=5.0,
        categorical_features=_cat_index(features) or None, early_stopping=False, random_state=7,
    )


# --------------------------------------------------------------------------- LightGBM twin

def lightgbm_available() -> bool:
    try:
        import lightgbm  # noqa: F401
    except ImportError:
        return False
    return True


def lgbm_regressor():
    import lightgbm as lgb

    return lgb.LGBMRegressor(
        objective="l1", learning_rate=0.05, n_estimators=500, num_leaves=15, min_child_samples=40,
        reg_lambda=1.0, subsample=1.0, colsample_bytree=1.0, random_state=7, deterministic=True,
        force_row_wise=True, n_jobs=1, verbose=-1,
    )


def fit_lgbm(features: list[str], x: pd.DataFrame, y: pd.Series) -> str:
    """Fit with early stopping on the latest 15% of the rows (time order), like the scikit-learn models.

    Returns the model as LightGBM's text format, cut at the best iteration: the bundle then loads
    without LightGBM installed (forecasts just carry no reasons), and the trees can be exported.
    """
    import lightgbm as lgb

    x = x[features].astype(float)
    n_val = max(1, int(round(len(x) * 0.15)))
    cats = [c for c in CATEGORICAL if c in features]
    model = lgbm_regressor()
    xv, yv = x.iloc[-n_val:], y.iloc[-n_val:]
    # LightGBM 4.6+ names the validation data eval_X / eval_y; older 4.x only has eval_set
    params = inspect.signature(model.fit).parameters
    val = {"eval_X": (xv,), "eval_y": (yv,)} if "eval_X" in params else {"eval_set": [(xv, yv)]}
    model.fit(x.iloc[:-n_val], y.iloc[:-n_val], eval_metric="l1", categorical_feature=cats or "auto",
              callbacks=[lgb.early_stopping(25, verbose=False)], **val)
    return model.booster_.model_to_string(num_iteration=model.best_iteration_ or None)


def load_lgbm(text: str | None):
    """A LightGBM Booster from the bundle's model text; None without the text or without LightGBM."""
    if not text or not lightgbm_available():
        return None
    import lightgbm as lgb

    return lgb.Booster(model_str=text)


def _booster(model):
    return load_lgbm(model) if isinstance(model, str) else model


def lgbm_contributions(model, x: pd.DataFrame, features: list[str]) -> np.ndarray:
    """Per-feature contributions (n x features) plus the base value in the last column; rows sum to the prediction."""
    return np.asarray(_booster(model).predict(x[features].astype(float), pred_contrib=True), dtype=float)


def lgbm_predict(model, x: pd.DataFrame, features: list[str]) -> np.ndarray:
    return np.asarray(_booster(model).predict(x[features].astype(float)), dtype=float)


class LgbmEstimator(RegressorMixin, BaseEstimator):
    """Just enough of a scikit-learn regressor around a Booster for permutation importance (the base classes
    supply the estimator tags scikit-learn 1.6+ checks)."""

    def __init__(self, booster, features: list[str]):
        self.booster, self.features = _booster(booster), features

    def fit(self, x, y=None):
        return self

    def predict(self, x) -> np.ndarray:
        x = x if isinstance(x, pd.DataFrame) else pd.DataFrame(x, columns=self.features)
        return lgbm_predict(self.booster, x, self.features)

    def score(self, x, y) -> float:
        return -float(np.mean(np.abs(np.asarray(y) - self.predict(x))))


# --------------------------------------------------------------------------- holding fuel flow per type

def fuel_flow_table(data: pd.DataFrame) -> dict:
    """Holding fuel flow (kg/min) per aircraft type.

    The fuel the rest of HoldingPattern reports for a hold is OpenAP fuel flow integrated over the
    hold's actual track. A forecast should match that, so a type with at least MIN_TYPE_HOLDS holds
    uses its own measured flow (total holding fuel / total holding minutes). Other types use OpenAP's
    level-holding flow (10,000 ft, 220 kt) scaled by how measured holds compare with it overall, and
    types OpenAP does not know use the overall measured flow.
    """
    if not {"hold_fuel_kg", "typecode", "hold_min"} <= set(data):
        return {"per_type_kg_min": {}, "measured_types": [], "openap_scale": 1.0, "default_kg_min": None, "holds_used": 0}
    h = data[(data["hold_min"] > 0) & data["hold_fuel_kg"].notna() & (data["hold_fuel_kg"] > 0)
             & data["typecode"].notna()]
    measured: dict[str, float] = {}
    level: dict[str, float] = {}
    num = den = 0.0
    for t, g in h.groupby("typecode"):
        flow = float(g["hold_fuel_kg"].sum() / g["hold_min"].sum())
        if len(g) >= MIN_TYPE_HOLDS:
            measured[str(t)] = round(flow, 2)
        lvl = holding_fuel_flow_kg_min(str(t))
        if lvl:
            level[str(t)] = lvl
            num += float(g["hold_fuel_kg"].sum())
            den += float(g["hold_min"].sum()) * lvl
    ratio = round(num / den, 3) if den > 0 else 1.0
    default = round(float(h["hold_fuel_kg"].sum() / h["hold_min"].sum()), 2) if len(h) else None
    types = sorted(set(data["typecode"].dropna().astype(str))) if "typecode" in data else []
    per_type: dict[str, float] = {}
    for t in types:
        if t in measured:
            per_type[t] = measured[t]
        else:
            lvl = level.get(t) or holding_fuel_flow_kg_min(t)
            if lvl:
                per_type[t] = round(lvl * ratio, 2)
    return {"per_type_kg_min": per_type, "measured_types": sorted(measured), "openap_scale": ratio,
            "default_kg_min": default, "holds_used": int(len(h))}


def fuel_flow_for(table: dict | None, typecode: str | None) -> float | None:
    if not table:
        return None
    if typecode and typecode in table["per_type_kg_min"]:
        return table["per_type_kg_min"][typecode]
    lvl = holding_fuel_flow_kg_min(typecode) if typecode else None
    if lvl:
        return round(lvl * table.get("openap_scale", 1.0), 2)
    return table.get("default_kg_min")


# --------------------------------------------------------------------------- the 80% range

RANGE_COVERAGE = 0.8
CALIBRATION_FRACTION = 0.15


def range_adjustment(df: pd.DataFrame, features: list[str], coverage: float = RANGE_COVERAGE) -> float:
    """Conformalised quantile regression (Romano et al., 2019): minutes to widen (or narrow) the p10-p90 range.

    Quantile models fitted on the older 85% of the rows are scored on the newest 15%; the conformity
    score of an arrival is how far it falls outside its range (negative inside). The ``coverage``
    quantile of those scores is the adjustment that would have given the target coverage on rows the
    models never saw. Boosted quantile models tend to give ranges that are too narrow out of sample.
    """
    n_cal = int(round(len(df) * CALIBRATION_FRACTION))
    if n_cal < 50:
        return 0.0
    fit, cal = df.iloc[:-n_cal], df.iloc[-n_cal:]
    y = fit["asma100_add_min"]
    lo = regressor(features, "quantile", QUANTILES[0]).fit(fit[features], y).predict(cal[features])
    hi = regressor(features, "quantile", QUANTILES[1]).fit(fit[features], y).predict(cal[features])
    yc = cal["asma100_add_min"].to_numpy()
    scores = np.maximum(lo - yc, yc - hi)
    level = min(1.0, np.ceil((n_cal + 1) * coverage) / n_cal)
    return round(float(np.quantile(scores, level, method="higher")), 3)


# --------------------------------------------------------------------------- the bundle

def fit_bundle(df: pd.DataFrame, features: list[str], version: str, with_explainer: bool = True) -> dict:
    """Every model of a forecast, fitted on ``df`` (rows in time order)."""
    y = df["asma100_add_min"]
    bundle: dict = {"features": features, "version": version, "main": "hist_gradient_boosting",
                    "regressor": regressor(features).fit(df[features], y)}
    bundle["range_adjust_min"] = range_adjustment(df, features)
    for q in QUANTILES:
        bundle[f"q{int(q * 100)}"] = regressor(features, "quantile", q).fit(df[features], y)
    bundle["classifier"] = None
    bundle["hold_minutes"] = None
    if df["held"].nunique() == 2 and int(df["held"].sum()) >= 20:
        bundle["classifier"] = classifier(features).fit(df[features], df["held"])
        held = df[df["held"] == 1]
        bundle["hold_minutes"] = hold_minutes_regressor(features, len(held)).fit(held[features], held["hold_min"])
    bundle["explainer"] = fit_lgbm(features, df, y) if with_explainer and lightgbm_available() else None
    bundle["fuel"] = fuel_flow_table(df)
    return bundle


def predict_frame(bundle: dict, x: pd.DataFrame, typecodes=None, booster=None) -> pd.DataFrame:
    """Score many rows: p10, p50, p90, hold_prob, exp_hold_min, exp_fuel_kg, exp_co2_kg (no reasons).

    ``booster``: the loaded LightGBM twin, when the caller keeps one (it is loaded here otherwise).
    """
    feats = bundle["features"]
    X = x.reindex(columns=feats).astype(float)
    main = bundle.get("main", "hist_gradient_boosting")
    if main == "lightgbm" and booster is None:
        booster = load_lgbm(bundle.get("explainer"))
    if main == "lightgbm" and booster is not None:
        p50 = lgbm_predict(booster, X, feats)
    else:
        # also the fallback for a LightGBM-main bundle on a machine without LightGBM
        p50 = bundle["regressor"].predict(X)
    out = pd.DataFrame({"p50": p50}, index=x.index)
    if bundle.get("q10") is not None and bundle.get("q90") is not None:
        adj = float(bundle.get("range_adjust_min") or 0.0)
        lo, hi = bundle["q10"].predict(X) - adj, bundle["q90"].predict(X) + adj
        # independent quantile models can cross; the range always brackets the median
        out["p10"] = np.minimum(lo, p50)
        out["p90"] = np.maximum(hi, p50)
    else:
        out["p10"] = out["p90"] = np.nan
    clf, hm = bundle.get("classifier"), bundle.get("hold_minutes")
    out["hold_prob"] = clf.predict_proba(X)[:, 1] if clf is not None else np.nan
    if clf is not None and hm is not None:
        out["exp_hold_min"] = out["hold_prob"] * np.clip(hm.predict(X), 0, None)
    else:
        out["exp_hold_min"] = np.nan
    if typecodes is None:
        typecodes = [None] * len(x)
    flows = np.array([fuel_flow_for(bundle.get("fuel"), t) if t is None or isinstance(t, str) else
                      fuel_flow_for(bundle.get("fuel"), None) for t in typecodes], dtype=float)
    out["exp_fuel_kg"] = out["exp_hold_min"] * flows
    out["exp_co2_kg"] = out["exp_fuel_kg"] * CO2_PER_KG_FUEL
    return out
