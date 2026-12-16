"""Export a trained forecast bundle as plain JSON trees, so a browser can forecast with no server.

The output (``site/data/model-trees.json``) holds every model of the forecast (median, p10/p90,
hold chance, hold minutes and the LightGBM twin with node covers for TreeSHAP), the holding fuel
table, the unimpeded ASMA references, the heavy aircraft types, the METAR rule and the turnaround
forecast (minutes on the ground and chance of taking off again within 6 hours).
``site/js/predict.js`` evaluates it; ``scripts/check-model.mjs`` proves that JavaScript and Python
agree on every test arrival (``models/model-check.json``, written here too).

Tree format, one object per tree, parallel arrays over nodes (node 0 is the root):

* ``f``: feature index (into ``features``), -1 for a leaf
* ``t``: threshold (go left when value <= t); for a categorical split, null
* ``c``: for a categorical split, the category values that go left (others known go right)
* ``k``: for a categorical split, the categories seen in training (others count as missing)
* ``m``: 1 when a missing value goes left
* ``l`` / ``r``: child node indices
* ``v``: leaf value (0 for internal nodes)

LightGBM trees use the same arrays plus ``n`` (node cover, for TreeSHAP) and ``z`` (LightGBM's
missing type per node: 0 none, 1 zero, 2 NaN).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from ..processing.analyze import HEAVY_TYPES, SECTORS
from .features import CATEGORICAL, METAR_MAX_AGE_S, RECENT_WINDOW_S
from .models import load_lgbm
from .turnaround import TURN_CATEGORICAL, predict_turnaround, turn_features

FORMAT = 1


def _f(v: float):
    """JSON number with full float64 precision (None for NaN/inf, which JSON cannot hold)."""
    v = float(v)
    return v if math.isfinite(v) else None


def _thr(v: float) -> float:
    """A split threshold; scikit-learn uses +inf ("every value goes left"), which JSON cannot hold, so it
    becomes the largest double (no feature value is infinite, so the comparison is unchanged)."""
    v = float(v)
    if math.isnan(v):
        raise ValueError("NaN split threshold")
    return max(-1.7976931348623157e308, min(1.7976931348623157e308, v))


def _bits(bitset_row: np.ndarray) -> list[int]:
    """Values set in one sklearn bitset row (8 x uint32 = categories 0..255)."""
    out = []
    for word_idx, word in enumerate(np.asarray(bitset_row, dtype=np.uint64)):
        for b in range(32):
            if (int(word) >> b) & 1:
                out.append(word_idx * 32 + b)
    return out


def _hgb_columns(est, features: list[str]):
    """For an HGB fitted on a DataFrame with categorical columns: the original feature index of each
    preprocessed column, and per categorical original index, the category values (code -> value)."""
    pre = getattr(est, "_preprocessor", None)
    if pre is None:
        return list(range(len(features))), {}
    order, cats = [], {}
    for name, trans, mask in pre.transformers_:
        if name == "remainder" or trans == "drop":
            continue
        idx = [i for i, m in enumerate(mask) if m] if np.asarray(mask).dtype == bool else list(mask)
        order += idx
        if hasattr(trans, "categories_"):
            for i, c in zip(idx, trans.categories_):
                cats[i] = [float(x) for x in c]
    return order, cats


def hgb_trees(est, features: list[str]) -> dict:
    """Trees of a fitted HistGradientBoosting model, in the exported format."""
    order, cats = _hgb_columns(est, features)
    known = est._bin_mapper.make_known_categories_bitsets()[0] if cats else None
    f_idx_map = est._bin_mapper.make_known_categories_bitsets()[1] if cats else None
    trees = []
    for it in est._predictors:
        (tp,) = it  # one tree per iteration (regression or binary classification)
        nodes = tp.nodes
        f, t, c, k, m, lft, rgt, v = [], [], [], [], [], [], [], []
        for n in nodes:
            leaf = bool(n["is_leaf"])
            orig = -1 if leaf else order[int(n["feature_idx"])]
            f.append(orig)
            m.append(int(n["missing_go_to_left"]))
            lft.append(int(n["left"]))
            rgt.append(int(n["right"]))
            v.append(_f(n["value"]) if leaf else 0.0)
            if not leaf and n["is_categorical"]:
                values = cats[orig]
                codes_left = _bits(tp.raw_left_cat_bitsets[int(n["bitset_idx"])])
                codes_known = _bits(known[int(f_idx_map[int(n["feature_idx"])])])
                t.append(None)
                c.append([values[x] for x in codes_left if x < len(values) and not math.isnan(values[x])])
                k.append([values[x] for x in codes_known if x < len(values) and not math.isnan(values[x])])
            else:
                t.append(None if leaf else _thr(n["num_threshold"]))
                c.append(None)
                k.append(None)
        tree = {"f": f, "t": t, "m": m, "l": lft, "r": rgt, "v": v}
        if any(x is not None for x in c):
            tree["c"], tree["k"] = c, k
        trees.append(tree)
    base = float(np.asarray(est._baseline_prediction).ravel()[0])
    return {"base": base, "trees": trees}


def lgbm_trees(text: str, features: list[str]) -> dict | None:
    """LightGBM twin trees with node covers (for TreeSHAP in the browser)."""
    booster = load_lgbm(text)
    if booster is None:
        return None
    dump = booster.dump_model()
    names = dump["feature_names"]
    fmap = [features.index(n) for n in names]
    trees = []
    for info in dump["tree_info"]:
        f, t, c, m, lft, rgt, v, cover, z = [], [], [], [], [], [], [], [], []

        def walk(node) -> int:
            i = len(f)
            for arr in (f, t, c, m, lft, rgt, v, cover, z):
                arr.append(None)
            if "leaf_value" in node or "split_feature" not in node:
                f[i], t[i], c[i], m[i], lft[i], rgt[i] = -1, None, None, 0, -1, -1
                v[i], cover[i], z[i] = _f(node.get("leaf_value", 0.0)), int(node.get("leaf_count", 0)), 0
                return i
            f[i] = fmap[int(node["split_feature"])]
            m[i] = 1 if node.get("default_left") else 0
            z[i] = {"None": 0, "Zero": 1, "NaN": 2}[node.get("missing_type", "None")]
            if node["decision_type"] == "==":
                t[i], c[i] = None, [float(x) for x in str(node["threshold"]).split("||")]
            else:
                t[i], c[i] = _thr(node["threshold"]), None
            v[i], cover[i] = 0.0, int(node.get("internal_count", 0))
            lft[i] = walk(node["left_child"])
            rgt[i] = walk(node["right_child"])
            return i

        walk(info["tree_structure"])
        tree = {"f": f, "t": t, "m": m, "z": z, "l": lft, "r": rgt, "v": v, "n": cover}
        if any(x is not None for x in c):
            tree["c"] = c
        trees.append(tree)
    return {"base": 0.0, "trees": trees}


def hour_table() -> list[list[float]]:
    """[sin, cos] of the time of day for minute 0..1439, with the expression of ``time_features`` (Python's libm;
    JavaScript's Math.sin differs in the last bit for some minutes, which can flip a split)."""
    out = []
    for minute in range(1440):
        hour = minute // 60 + (minute % 60) / 60.0
        out.append([math.sin(2 * math.pi * hour / 24), math.cos(2 * math.pi * hour / 24)])
    return out


COMMON_TYPES = ["A19N", "A20N", "A21N", "A319", "A320", "A321", "AT45", "AT72", "AT75", "AT76", "B37M", "B38M",
                "B39M", "B737", "B738", "B739", "B752", "B753", "DH8D", "E190", "E195", "CRJ7", "CRJ9", "Q400"]


def export_bundle(bundle: dict, refs: dict | None = None, cfg=None, extra_types=()) -> dict:
    """The whole forecast as JSON.

    ``extra_types``: aircraft types to give an OpenAP level-holding fuel flow for, beyond those the
    fuel table already has (the browser has no OpenAP).
    """
    from ..enrich.fuel import holding_fuel_flow_kg_min

    feats = bundle["features"]
    tz = cfg["airport"]["timezone"] if cfg else "Asia/Kolkata"
    headings = {str(r["ident"]): float(r["heading_true"]) for r in cfg["airport"]["runways"]} if cfg else {}
    fuel = dict(bundle.get("fuel") or {})
    if fuel:
        types = sorted({t for t in [*COMMON_TYPES, *HEAVY_TYPES, *extra_types] if isinstance(t, str)}
                       - set(fuel.get("per_type_kg_min", {})))
        fuel["openap_level_kg_min"] = {t: f for t in types if (f := holding_fuel_flow_kg_min(t))}
    out: dict = {
        "format": FORMAT, "version": bundle["version"], "features": feats,
        "categorical": [f for f in CATEGORICAL if f in feats], "main": bundle.get("main", "hist_gradient_boosting"),
        "runways": bundle.get("runways"), "runwayHeadings": headings, "sectors": SECTORS,
        "heavy_types": sorted(HEAVY_TYPES),
        "timezone": tz, "metar_max_age_s": METAR_MAX_AGE_S, "recent_window_s": RECENT_WINDOW_S,
        "range_adjust_min": float(bundle.get("range_adjust_min") or 0.0),
        # sine and cosine of the local time for each minute of the day, as Python computes them
        "hour_table": hour_table(),
        "co2_per_kg_fuel": 3.16, "fuel": fuel or None,
        "models": {"p50": hgb_trees(bundle["regressor"], feats)},
    }
    for q in ("q10", "q90"):
        if bundle.get(q) is not None:
            out["models"][q] = hgb_trees(bundle[q], feats)
    if bundle.get("classifier") is not None:
        out["models"]["hold"] = hgb_trees(bundle["classifier"], feats) | {"link": "logistic"}
    if bundle.get("hold_minutes") is not None:
        out["models"]["hold_min"] = hgb_trees(bundle["hold_minutes"], feats)
    lg = lgbm_trees(bundle.get("explainer"), feats) if bundle.get("explainer") else None
    if lg is not None:
        out["models"]["explain"] = lg
    if refs and 100 in refs:
        out["asma_ref"] = refs[100]
    turn = bundle.get("turnaround")
    if turn is not None:
        tf = turn["features"]
        out["turnaround"] = {"features": tf, "categorical": [c for c in TURN_CATEGORICAL if c in tf],
                             "vocab": turn["vocab"], "max_gap_h": turn.get("max_gap_h", 6.0),
                             "turn": hgb_trees(turn["regressor"], tf)}
        if turn.get("classifier") is not None:
            out["turnaround"]["depart"] = hgb_trees(turn["classifier"], tf) | {"link": "logistic"}
    return out


def export_model(model_dir: str | Path, out_path: str | Path, check_path: str | Path | None = None, cfg=None) -> dict:
    """Write the browser model (and the JS-vs-Python check file) from a trained model directory."""
    import joblib

    from ..processing.kpi import load_refs

    model_dir = Path(model_dir)
    bundle = joblib.load(model_dir / "asma_model.joblib")
    refs = load_refs(model_dir / "asma_reference.json")
    rows_path = model_dir / "test_features.parquet"
    rows = pd.read_parquet(rows_path) if rows_path.exists() else None
    types = rows["typecode"].dropna().unique().tolist() if rows is not None and "typecode" in rows else []
    doc = export_bundle(bundle, refs, cfg, extra_types=types)
    res = {"model_bytes": write_json(doc, out_path), "version": bundle["version"]}
    if check_path is not None and rows is not None:
        check = check_document(bundle, rows, rows["typecode"].tolist() if "typecode" in rows else None,
                               cfg_tz=cfg["airport"]["timezone"] if cfg else None)
        res["check_bytes"] = write_json(check, check_path)
        res["check_rows"] = len(rows)
    return res


CHECK_METARS = [
    "VOMM 081530Z 05006KT 1500 FU NSC 27/22 Q1012 NOSIG",
    "METAR VOMM 071000Z 24015G25KT 3000 TSRA FEW015CB BKN020 25/23 Q1008 TEMPO 1500",
    "VOMM 010000Z 07010KT CAVOK 30/20 Q1010",
    "VOMM 151130Z VRB03KT 4000 HZ SCT020 OVC080 31/24 Q1009 NOSIG",
    "VOMM 031100Z 13010KT 5000 HZ FEW020 FEW025TCU SCT100 32/26 Q1011 NOSIG",
    "VOMM 120300Z 36008MPS 0800 -SHRA BR BKN008 24/23 Q1004 BECMG 2000",
]


def check_document(bundle: dict, rows: pd.DataFrame, typecodes: list | None = None, n_reasons: int = 300,
                   cfg_tz: str | None = None) -> dict:
    """Python's forecasts for ``rows``, for scripts/check-model.mjs to compare with JavaScript."""
    from ..enrich.metar import decode_metar
    from .features import weather_features
    from .predict import Predictor

    pred = Predictor.__new__(Predictor)
    pred.bundle, pred.reg, pred.clf = bundle, bundle["regressor"], bundle.get("classifier")
    pred.explainer, pred.features = load_lgbm(bundle.get("explainer")), bundle["features"]
    pred.version, pred.runways = bundle["version"], bundle.get("runways")
    pred.turn = bundle.get("turnaround")
    X = rows.reindex(columns=pred.features).astype(float).reset_index(drop=True)
    tc = list(typecodes) if typecodes is not None else [None] * len(X)
    tc = [t if isinstance(t, str) else None for t in tc]
    fc = pred.predict_frame(X, tc)
    doc = {"version": bundle["version"], "features": pred.features,
           "rows": [[_f(x) for x in r] for r in X.to_numpy()], "typecodes": tc,
           "expected": {k: [_f(x) for x in fc[k]] for k in ("p10", "p50", "p90", "hold_prob", "exp_hold_min",
                                                             "exp_fuel_kg", "exp_co2_kg")}}
    if pred.explainer is not None:
        from .models import lgbm_contributions

        sub = X.iloc[:n_reasons]
        doc["contrib"] = [[_f(x) for x in r] for r in lgbm_contributions(pred.explainer, sub, pred.features)]
        doc["reasons"] = [[r["text"] for r in rs] for rs in pred.reasons_frame(sub)]
    need = {"asma100_entry_ts", "unimpeded_s", "callsign"}
    if pred.turn is not None and need <= set(rows.columns):
        tz = cfg_tz or "Asia/Kolkata"
        r = rows.reset_index(drop=True)
        eta = r["asma100_entry_ts"].to_numpy(float) + r["unimpeded_s"].to_numpy(float) + fc["p50"].to_numpy(float) * 60
        tx = pd.DataFrame([turn_features(p, e, c, t, w, pred.turn["vocab"], tz) for p, e, c, t, w in
                           zip(fc["p50"], eta, r["callsign"], tc, X["wake_heavy"] if "wake_heavy" in X else [0.0] * len(X))])
        turn, prob = predict_turnaround(pred.turn, tx)
        cs = [c if isinstance(c, str) else None for c in r["callsign"]]
        doc["turn"] = {"timezone": tz, "entry_ts": [_f(x) for x in r["asma100_entry_ts"]],
                       "unimpeded_s": [_f(x) for x in r["unimpeded_s"]], "callsigns": cs,
                       "inputs": [[_f(x) for x in row] for row in tx[pred.turn["features"]].to_numpy()],
                       "expected": {"eta_ts": [_f(x) for x in eta], "turn_min": [_f(x) for x in turn],
                                    "depart_prob": [_f(x) for x in prob],
                                    "next_takeoff_ts": [_f(x) for x in eta + turn * 60.0]}}
    doc["metar"] = [{"raw": raw, "decoded": {k: (None if v is None or (isinstance(v, float) and math.isnan(v)) else v)
                                             for k, v in weather_features(decode_metar(raw), 71.0).items()}}
                    for raw in CHECK_METARS]
    return doc


def write_json(doc: dict, path: str | Path) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, separators=(",", ":"), allow_nan=False)
    p.write_text(text, encoding="utf-8")
    return len(text)
