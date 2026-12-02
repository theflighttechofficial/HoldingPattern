"""Load the trained bundle and score one arrival."""

from __future__ import annotations

from pathlib import Path

import joblib
import pandas as pd


class Predictor:
    def __init__(self, path: str | Path):
        bundle = joblib.load(path)
        self.reg = bundle["regressor"]
        self.clf = bundle.get("classifier")
        self.features = bundle["features"]
        self.version = bundle["version"]

    @classmethod
    def maybe_load(cls, model_dir: str | Path) -> "Predictor | None":
        path = Path(model_dir) / "asma_model.joblib"
        return cls(path) if path.exists() else None

    def predict(self, feats: dict) -> dict:
        x = pd.DataFrame([feats]).reindex(columns=self.features).astype(float)
        out = {"pred_asma_add_min": float(self.reg.predict(x)[0]), "pred_hold_prob": None}
        if self.clf is not None:
            out["pred_hold_prob"] = float(self.clf.predict_proba(x)[0, 1])
        return out
