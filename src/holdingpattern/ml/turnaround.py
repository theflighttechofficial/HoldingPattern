"""Turnaround at the airport: how long an aircraft stays on the ground between landing and its next take-off.

Pairing: each landing is paired with the same airframe's (ICAO hex) next take-off from this airport, when it
comes within ``TURN_MAX_S`` of the landing and before that airframe lands here again. A landing with no such
take-off is unpaired (a night stop, a longer stay, or a departure the receivers missed).

Forecast, made when the arrival crosses 100 NM inbound, together with the delay forecast:

* the landing time it expects: 100 NM crossing + unimpeded time for the entry direction, runway and wake
  class + the forecast extra minutes;
* ``turn_min``: minutes on the ground, from a gradient-boosting model on the forecast extra minutes, airline
  (callsign prefix), aircraft type, wake class and the local time and weekday of the expected landing;
* ``depart_prob``: chance that the aircraft takes off again within 6 hours;
* ``next_takeoff_ts``: expected landing + ``turn_min``.

The baseline is the median turnaround per airline and type in the training data (airline, then everything,
when a pair has too few turns). Trailing medians of recent turnarounds (same airline and type over 7 days,
the whole airport over 3 hours) were tried as inputs; their effect is reported as an ablation.
"""

from __future__ import annotations

import logging
import math
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.metrics import brier_score_loss, roc_auc_score

log = logging.getLogger(__name__)

TURN_MAX_S = 6 * 3600.0
MAX_AIRLINES = 30           # airlines (callsign prefixes) and aircraft types with their own category;
MAX_TYPES = 25              # rarer ones count as unknown
MIN_BASELINE_TURNS = 5      # turns an airline + type pair needs before the baseline uses its own median
OOF_FOLDS = 5
TURN_FEATURES = ["pred_add_min", "eta_hour_sin", "eta_hour_cos", "eta_dow", "airline_idx", "type_idx", "wake_heavy"]
TURN_CATEGORICAL = ["airline_idx", "type_idx"]
RECENT_FEATURES = ["turn_med_airline_type_7d", "turn_med_airline_7d", "turn_med_airport_3h"]


def airline_code(callsign) -> str | None:
    """The ICAO airline designator: the first three letters of the callsign."""
    if not isinstance(callsign, str) or len(callsign) < 4 or not callsign[:3].isalpha():
        return None
    return callsign[:3].upper()


# ---------------------------------------------------------------------------------------------- pairing
def pair_turnarounds(flights: pd.DataFrame, max_gap_s: float = TURN_MAX_S) -> pd.DataFrame:
    """One row per landing (arrival flights), with the same airframe's next take-off when it pairs."""
    cols = ["flight_id", "icao", "callsign", "airline", "typecode", "landing_ts", "dep_flight_id", "dep_callsign",
            "takeoff_ts", "turnaround_min", "paired"]
    if flights.empty or not {"kind", "icao", "flight_id", "landing_ts", "takeoff_ts"} <= set(flights.columns):
        return pd.DataFrame(columns=cols).astype({"landing_ts": float, "takeoff_ts": float, "turnaround_min": float,
                                                  "paired": bool})
    flights = flights.assign(**{c: flights[c] if c in flights else None for c in ("callsign", "airline", "typecode")})
    arr = flights[(flights["kind"] == "arrival") & flights["landing_ts"].notna()]
    dep = flights[flights["takeoff_ts"].notna() & flights["kind"].isin(["departure", "local"])]
    lands = flights[flights["landing_ts"].notna()]
    deps = {k: (g["takeoff_ts"].to_numpy(float)[o], g["flight_id"].to_numpy()[o], g["callsign"].to_numpy()[o])
            for k, g in dep.groupby("icao") for o in [np.argsort(g["takeoff_ts"].to_numpy(float), kind="stable")]}
    landed = {k: np.sort(g["landing_ts"].to_numpy(float)) for k, g in lands.groupby("icao")}
    rows = []
    for r in arr.itertuples(index=False):
        land = float(r.landing_ts)
        out = {"flight_id": r.flight_id, "icao": r.icao, "callsign": r.callsign, "airline": r.airline,
               "typecode": r.typecode, "landing_ts": land, "dep_flight_id": None, "dep_callsign": None,
               "takeoff_ts": np.nan}
        d = deps.get(r.icao)
        if d is not None:
            i = int(np.searchsorted(d[0], land, "right"))
            if i < len(d[0]) and d[0][i] - land <= max_gap_s:
                ls = landed[r.icao]
                j = int(np.searchsorted(ls, land, "right"))
                if j >= len(ls) or ls[j] >= d[0][i]:      # no other landing of this airframe in between
                    out.update(dep_flight_id=d[1][i], dep_callsign=d[2][i], takeoff_ts=float(d[0][i]))
        rows.append(out)
    df = pd.DataFrame(rows, columns=cols[:-2])
    df["turnaround_min"] = (df["takeoff_ts"] - df["landing_ts"]) / 60.0
    df["paired"] = df["takeoff_ts"].notna()
    return df.sort_values("landing_ts").reset_index(drop=True)


def _stats(v: pd.Series) -> dict:
    v = v.dropna()
    if v.empty:
        return {"n_turns": 0}
    return {"n_turns": int(len(v)), "median_min": round(float(v.median()), 1),
            "p25_min": round(float(v.quantile(0.25)), 1), "p75_min": round(float(v.quantile(0.75)), 1)}


def pairing_summary(pairs: pd.DataFrame, min_turns: int = 10) -> dict:
    """Pairing rate and turnaround distribution, overall, per airline and per aircraft type."""
    n = int(len(pairs))
    out = {"n_landings": n, "n_paired": int(pairs["paired"].sum()) if n else 0,
           "pairing_rate": round(float(pairs["paired"].mean()), 3) if n else None,
           "max_gap_h": TURN_MAX_S / 3600, "rule": "the same airframe's (ICAO hex) next take-off from this airport "
           "within 6 hours of landing, with no other landing of it in between"} | _stats(pairs["turnaround_min"])

    def table(key: str) -> list[dict]:
        rows = []
        for k, g in pairs.groupby(key):
            s = _stats(g["turnaround_min"])
            if s["n_turns"] >= min_turns:
                rows.append({key: k, "n_landings": int(len(g)), "pairing_rate": round(float(g["paired"].mean()), 3)} | s)
        return sorted(rows, key=lambda r: -r["n_turns"])

    out["by_airline"] = table("airline") if "airline" in pairs else []
    out["by_type"] = table("typecode") if "typecode" in pairs else []
    return out


def spot_check(pairs: pd.DataFrame, tz: str, n: int = 50, seed: int = 7) -> pd.DataFrame:
    """``n`` random pairs with readable local times and an empty ``ok`` column, for checking by hand."""
    p = pairs[pairs["paired"]]
    p = p.sample(min(n, len(p)), random_state=seed).sort_values("landing_ts")
    local = lambda s: pd.to_datetime(s, unit="s", utc=True).dt.tz_convert(ZoneInfo(tz)).dt.strftime("%Y-%m-%d %H:%M")  # noqa: E731
    return pd.DataFrame({
        "icao": p["icao"], "airline": p["airline"], "typecode": p["typecode"],
        "arrival_callsign": p["callsign"], "landed_local": local(p["landing_ts"]),
        "departure_callsign": p["dep_callsign"], "took_off_local": local(p["takeoff_ts"]),
        "turnaround_min": p["turnaround_min"].round(1), "arrival_flight_id": p["flight_id"],
        "departure_flight_id": p["dep_flight_id"], "ok": "",
    })


# ---------------------------------------------------------------------------------------------- features
def vocabulary(df: pd.DataFrame) -> dict:
    """Most frequent airlines (callsign prefixes) and types, each mapped to a category number."""
    al = df["callsign"].map(airline_code).value_counts()
    ty = df["typecode"].dropna().value_counts()
    return {"airlines": sorted(al.index[:MAX_AIRLINES].tolist()), "types": sorted(ty.index[:MAX_TYPES].tolist())}


def eta_features(eta_ts: float, tz: str) -> dict:
    if eta_ts is None or not math.isfinite(float(eta_ts)):
        return {"eta_hour_sin": np.nan, "eta_hour_cos": np.nan, "eta_dow": np.nan}
    local = pd.Timestamp(eta_ts, unit="s", tz="UTC").tz_convert(ZoneInfo(tz))
    hour = local.hour + local.minute / 60.0
    return {"eta_hour_sin": math.sin(2 * math.pi * hour / 24), "eta_hour_cos": math.cos(2 * math.pi * hour / 24),
            "eta_dow": float(local.weekday())}


def turn_features(pred_add_min: float, eta_ts: float, callsign, typecode, wake_heavy: float, vocab: dict, tz: str) -> dict:
    """The inputs of one turnaround forecast (the live path; ``turn_frame`` is the same for many rows)."""
    al, ty = airline_code(callsign), typecode if isinstance(typecode, str) else None
    a_idx = {a: i for i, a in enumerate(vocab["airlines"])}
    t_idx = {t: i for i, t in enumerate(vocab["types"])}
    return {"pred_add_min": float(pred_add_min)} | eta_features(eta_ts, tz) | {
        "airline_idx": float(a_idx[al]) if al in a_idx else np.nan,
        "type_idx": float(t_idx[ty]) if ty in t_idx else np.nan,
        "wake_heavy": float(wake_heavy)}


def turn_frame(data: pd.DataFrame, pred_add_min: np.ndarray, vocab: dict, tz: str) -> pd.DataFrame:
    """Turnaround inputs for rows of the delay training frame, given the delay forecast for each row."""
    pred = np.asarray(pred_add_min, float)
    unimpeded_s = (data["asma100_min"] - data["asma100_add_min"]).to_numpy(float) * 60.0
    eta = data["asma100_entry_ts"].to_numpy(float) + unimpeded_s + pred * 60.0
    rows = [turn_features(p, e, c, t, w, vocab, tz) for p, e, c, t, w in
            zip(pred, eta, data["callsign"], data["typecode"], data["wake_heavy"])]
    out = pd.DataFrame(rows, index=data.index)
    out["eta_ts"] = eta
    return out


def recent_medians(d: pd.DataFrame) -> pd.DataFrame:
    """Trailing turnaround medians known at each row's 100 NM crossing (turns completed before it).
    ``d``: the delay training frame joined with its pairs (``_join``)."""
    t = d["asma100_entry_ts"].to_numpy(float)
    p = d[d["paired"]].sort_values("takeoff_ts")
    out = pd.DataFrame(index=d.index)

    def trailing(keys, window, name):
        res = np.full(len(d), np.nan)
        groups = {k: (g["takeoff_ts"].to_numpy(float), g["turnaround_min"].to_numpy(float))
                  for k, g in p.groupby(keys)} if keys else {(): (p["takeoff_ts"].to_numpy(float), p["turnaround_min"].to_numpy(float))}
        for i, (r, ti) in enumerate(zip(d.to_dict("records"), t)):
            g = groups.get(tuple(r[k] for k in keys))
            if g is None:
                continue
            a, b = np.searchsorted(g[0], ti - window), np.searchsorted(g[0], ti)
            if b > a:
                res[i] = float(np.median(g[1][a:b]))
        out[name] = res

    trailing(["al", "typecode"], 7 * 86400.0, "turn_med_airline_type_7d")
    trailing(["al"], 7 * 86400.0, "turn_med_airline_7d")
    trailing([], 3 * 3600.0, "turn_med_airport_3h")
    return out


# ---------------------------------------------------------------------------------------------- models
def _cat(features: list[str]) -> list[int] | None:
    return [features.index(c) for c in TURN_CATEGORICAL if c in features] or None


def turn_regressor(features: list[str]) -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        loss="absolute_error", learning_rate=0.05, max_iter=500, max_leaf_nodes=15, min_samples_leaf=40,
        l2_regularization=1.0, categorical_features=_cat(features), early_stopping=True,
        validation_fraction=0.15, n_iter_no_change=25, random_state=7)


def depart_classifier(features: list[str]) -> HistGradientBoostingClassifier:
    return HistGradientBoostingClassifier(
        learning_rate=0.05, max_iter=300, max_leaf_nodes=15, min_samples_leaf=40, l2_regularization=1.0,
        categorical_features=_cat(features), early_stopping=True, validation_fraction=0.15,
        n_iter_no_change=25, random_state=7)


def out_of_fold_delay(data: pd.DataFrame, features: list[str], folds: int = OOF_FOLDS) -> np.ndarray:
    """Delay forecasts for rows the delay model was not fitted on: ``folds`` contiguous time blocks, each
    predicted by a median regressor fitted on the others. The turnaround model trains on these, so it sees
    forecast errors like the live ones rather than in-sample fits."""
    from .models import regressor

    pred = np.full(len(data), np.nan)
    idx = np.arange(len(data))
    for block in np.array_split(idx, folds):
        if len(block) == 0:
            continue
        rest = np.setdiff1d(idx, block)
        m = regressor(features).fit(data.iloc[rest][features], data.iloc[rest]["asma100_add_min"])
        pred[block] = m.predict(data.iloc[block][features])
    return pred


def baseline_table(df: pd.DataFrame) -> dict:
    """Median turnaround per airline + type, per airline, and overall (``df`` has airline codes in ``al``)."""
    paired = df[df["turnaround_min"].notna()]
    pair_med = {f"{a}|{t}": round(float(g.median()), 3) for (a, t), g in paired.groupby(["al", "typecode"])["turnaround_min"]
                if len(g) >= MIN_BASELINE_TURNS}
    al_med = {a: round(float(g.median()), 3) for a, g in paired.groupby("al")["turnaround_min"] if len(g) >= MIN_BASELINE_TURNS}
    return {"airline_type": pair_med, "airline": al_med, "all": round(float(paired["turnaround_min"].median()), 3)}


def baseline_turn(table: dict, airline, typecode) -> float:
    v = table["airline_type"].get(f"{airline}|{typecode}")
    if v is None:
        v = table["airline"].get(airline, table["all"])
    return float(v)


def fit_turnaround(frame: pd.DataFrame, features: list[str], vocab: dict) -> dict:
    """``frame``: turnaround inputs plus ``turnaround_min`` (NaN when unpaired), ``paired``, ``al``, ``typecode``."""
    paired = frame[frame["paired"]]
    model = {"features": features, "vocab": vocab, "max_gap_h": TURN_MAX_S / 3600,
             "regressor": turn_regressor(features).fit(paired[features], paired["turnaround_min"]),
             "classifier": None, "baseline": baseline_table(frame)}
    if frame["paired"].nunique() == 2 and min(frame["paired"].sum(), (~frame["paired"]).sum()) >= 20:
        model["classifier"] = depart_classifier(features).fit(frame[features], frame["paired"].astype(int))
    return model


def predict_turnaround(model: dict, x: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    feats = model["features"]
    turn = model["regressor"].predict(x[feats])
    prob = (model["classifier"].predict_proba(x[feats])[:, 1] if model.get("classifier") is not None
            else np.full(len(x), np.nan))
    return turn, prob


def _join(data: pd.DataFrame, pairs: pd.DataFrame) -> pd.DataFrame:
    p = pairs[["flight_id", "takeoff_ts", "turnaround_min", "paired", "dep_callsign"]]
    out = data.merge(p, on="flight_id", how="left")
    out["paired"] = out["paired"].fillna(False).astype(bool)
    out["al"] = out["callsign"].map(airline_code)
    return out


def _with(df: pd.DataFrame, extra: pd.DataFrame) -> pd.DataFrame:
    """``df`` with the columns of ``extra`` (same index); ``extra`` wins where both have one (wake_heavy)."""
    return pd.concat([df.drop(columns=[c for c in extra if c in df]), extra], axis=1)


def _mae(a, b) -> float:
    return round(float(np.mean(np.abs(np.asarray(a, float) - np.asarray(b, float)))), 2)


def evaluate_and_fit(data: pd.DataFrame, pairs: pd.DataFrame, delay_features: list[str], cutoff: float,
                     test_delay_pred: np.ndarray, tz: str) -> tuple[dict, dict | None, dict | None]:
    """Score the turnaround forecast on the test period and fit the deployable model on everything.

    ``data``: the delay training frame (time order); ``pairs``: ``pair_turnarounds(flights)``; ``cutoff``: the delay model's train/test split time;
    ``test_delay_pred``: the split delay model's forecasts for the test rows (what the live path would have).
    Returns (metrics, split model, final model); models are None with too few turns.
    """
    metrics: dict = {"pairing": pairing_summary(pairs)}
    d = _join(data, pairs)
    if int(d["paired"].sum()) < 100:
        metrics["skipped"] = f"only {int(d['paired'].sum())} paired turnarounds; backfill more days"
        return metrics, None, None
    train_m = (d["asma100_entry_ts"] < cutoff).to_numpy()
    tr, te = d[train_m].copy(), d[~train_m].copy()
    vocab = vocabulary(tr)
    tr_pred = out_of_fold_delay(tr, delay_features)
    tr = _with(tr, turn_frame(tr, tr_pred, vocab, tz))
    te = _with(te, turn_frame(te, np.asarray(test_delay_pred, float), vocab, tz))
    split = fit_turnaround(tr, TURN_FEATURES, vocab)
    turn, prob = predict_turnaround(split, te)
    te["pred_turn_min"], te["depart_prob"] = turn, prob
    te["base_turn_min"] = [baseline_turn(split["baseline"], a, t) for a, t in zip(te["al"], te["typecode"])]
    tp = te[te["paired"]]
    model_mae, base_mae = _mae(tp["turnaround_min"], tp["pred_turn_min"]), _mae(tp["turnaround_min"], tp["base_turn_min"])

    # next take-off as forecast at 100 NM: both the landing time and the turnaround are forecasts
    unimp_s = (tp["asma100_min"] - tp["asma100_add_min"]) * 60.0
    median_add = float(tr["asma100_add_min"].median())
    next_model = tp["eta_ts"] + tp["pred_turn_min"] * 60.0
    next_base = tp["asma100_entry_ts"] + unimp_s + median_add * 60.0 + tp["base_turn_min"] * 60.0
    metrics |= {
        "target": "minutes from landing to the same airframe's next take-off from this airport (paired landings)",
        "features": TURN_FEATURES, "n_train_turns": int(tr["paired"].sum()), "n_test_turns": int(len(tp)),
        "turnaround": {"model_mae_min": model_mae, "baseline_mae_min": base_mae,
                       "improvement_pct": round(100 * (1 - model_mae / base_mae), 1) if base_mae else None,
                       "baseline": "median turnaround per airline and type in the training period"},
        "next_takeoff_from_100nm": {
            "model_mae_min": _mae(tp["takeoff_ts"] / 60, next_model / 60),
            "baseline_mae_min": _mae(tp["takeoff_ts"] / 60, next_base / 60),
            "model": "100 NM time + unimpeded time + forecast extra minutes + forecast turnaround",
            "baseline": "100 NM time + unimpeded time + median extra minutes + median turnaround per airline and type"},
        "by_airline": _by_airline(tp),
    }
    if split.get("classifier") is not None and te["paired"].nunique() == 2:
        y = te["paired"].astype(int)
        metrics["departs_within_6h"] = {
            "auc": round(float(roc_auc_score(y, te["depart_prob"])), 3),
            "brier": round(float(brier_score_loss(y, te["depart_prob"])), 4),
            "base_rate": round(float(tr["paired"].mean()), 3), "n_test": int(len(te))}

    # ablation: trailing turnaround medians as extra inputs
    rm = recent_medians(d)
    tr2, te2 = pd.concat([tr, rm[train_m]], axis=1), pd.concat([te, rm[~train_m].set_axis(te.index)], axis=1)
    feats2 = TURN_FEATURES + RECENT_FEATURES
    m2 = turn_regressor(feats2).fit(tr2[tr2["paired"]][feats2], tr2[tr2["paired"]]["turnaround_min"])
    tp2 = te2[te2["paired"]]
    metrics["ablation_recent_medians"] = {
        "features_added": RECENT_FEATURES, "model_mae_min": _mae(tp2["turnaround_min"], m2.predict(tp2[feats2])),
        "without_mae_min": model_mae,
        "used": False, "note": "reported only: the deployed model leaves them out, since a live session "
                               "starts with no turnaround history"}

    # the deployable model: every row, with out-of-fold delay forecasts as its input
    full = d.copy()
    vocab_all = vocabulary(full)
    full = _with(full, turn_frame(full, out_of_fold_delay(full, delay_features), vocab_all, tz))
    final = fit_turnaround(full, TURN_FEATURES, vocab_all)
    return metrics, split, final


def _by_airline(tp: pd.DataFrame, min_turns: int = 20) -> list[dict]:
    rows = []
    for a, g in tp.groupby("airline"):
        if len(g) >= min_turns:
            rows.append({"airline": a, "n": int(len(g)), "model_mae_min": _mae(g["turnaround_min"], g["pred_turn_min"]),
                         "baseline_mae_min": _mae(g["turnaround_min"], g["base_turn_min"]),
                         "median_turn_min": round(float(g["turnaround_min"].median()), 1)})
    return sorted(rows, key=lambda r: -r["n"])
