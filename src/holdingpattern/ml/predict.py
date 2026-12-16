"""Load the trained bundle and score one arrival (or many)."""

from __future__ import annotations

from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from .explain import reasons as explain_reasons
from .models import lgbm_contributions, load_lgbm, predict_frame
from .turnaround import predict_turnaround, turn_features, turn_frame


def _num(v, nd: int = 2):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else round(float(v), nd)


class Predictor:
    def __init__(self, path: str | Path):
        bundle = joblib.load(path)
        # bundles from before the forecast ranges only carry regressor + classifier; the missing models are None
        self.bundle = bundle
        self.reg = bundle["regressor"]
        self.clf = bundle.get("classifier")
        # the LightGBM twin (reasons); None when the bundle has none or LightGBM is not installed
        self.explainer = load_lgbm(bundle.get("explainer"))
        self.features = bundle["features"]
        self.version = bundle["version"]
        self.runways = bundle.get("runways")
        # the turnaround forecast (bundles from before it have none)
        self.turn = bundle.get("turnaround")

    @classmethod
    def maybe_load(cls, model_dir: str | Path) -> "Predictor | None":
        path = Path(model_dir) / "asma_model.joblib"
        return cls(path) if path.exists() else None

    def predict_frame(self, x: pd.DataFrame, typecodes=None, with_reasons: bool = False) -> pd.DataFrame:
        out = predict_frame(self.bundle, x, typecodes, booster=self.explainer)
        if with_reasons:
            out["reasons"] = self.reasons_frame(x)
        return out

    def reasons_frame(self, x: pd.DataFrame, top: int = 3) -> list[list[dict]]:
        if self.explainer is None:
            return [[] for _ in range(len(x))]
        X = x.reindex(columns=self.features).astype(float)
        contrib = lgbm_contributions(self.explainer, X, self.features)
        rows = X.to_dict("records")
        return [explain_reasons(c, self.features, r, top=top, runways=self.runways) for c, r in zip(contrib, rows)]

    def predict(self, feats: dict, typecode: str | None = None) -> dict:
        x = pd.DataFrame([feats]).reindex(columns=self.features).astype(float)
        p = predict_frame(self.bundle, x, [typecode], booster=self.explainer).iloc[0]
        out = {
            "p10": _num(p["p10"]), "p50": _num(p["p50"]), "p90": _num(p["p90"]),
            "hold_prob": _num(p["hold_prob"], 3), "exp_hold_min": _num(p["exp_hold_min"]),
            "exp_fuel_kg": _num(p["exp_fuel_kg"], 1), "exp_co2_kg": _num(p["exp_co2_kg"], 1),
            "reasons": self.reasons_frame(x)[0],
        }
        # names used before the ranges existed (stored predictions, the bus, the web feed)
        out["pred_asma_add_min"] = float(p["p50"])
        out["pred_hold_prob"] = out["hold_prob"]
        return out

    def turnaround_frame(self, data: pd.DataFrame, pred_add_min, tz: str) -> pd.DataFrame | None:
        """Turnaround forecasts for rows of a training frame (replays), given their delay forecasts."""
        if self.turn is None:
            return None
        x = turn_frame(data, np.asarray(pred_add_min, float), self.turn["vocab"], tz)
        turn, prob = predict_turnaround(self.turn, x)
        return pd.DataFrame({"eta_ts": x["eta_ts"].to_numpy(), "turn_min": turn, "depart_prob": prob,
                             "next_takeoff_ts": x["eta_ts"].to_numpy() + turn * 60.0}, index=data.index)

    def predict_turnaround(self, pred_add_min: float, entry_ts: float, unimpeded_s: float | None, callsign,
                           typecode, wake_heavy: float, tz: str) -> dict | None:
        """When the aircraft will take off from this airport again, forecast at 100 NM together with its delay.

        The expected landing is the 100 NM time + the unimpeded time + the forecast extra minutes; the next
        take-off adds the forecast turnaround. None when the bundle has no turnaround model or the unimpeded
        time is unknown."""
        if self.turn is None or unimpeded_s is None or pred_add_min is None:
            return None
        eta = float(entry_ts) + float(unimpeded_s) + float(pred_add_min) * 60.0
        x = pd.DataFrame([turn_features(pred_add_min, eta, callsign, typecode, wake_heavy, self.turn["vocab"], tz)])
        turn, prob = predict_turnaround(self.turn, x)
        return {"eta_ts": round(eta, 1), "turn_min": _num(turn[0], 1), "depart_prob": _num(prob[0], 3),
                "next_takeoff_ts": round(eta + float(turn[0]) * 60.0, 1)}
