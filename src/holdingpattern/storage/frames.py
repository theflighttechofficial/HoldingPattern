"""Normalise DataFrames to a table schema before writing (column order, timestamps, nullable ints)."""

from __future__ import annotations

import pandas as pd

from .schema import TABLES


def to_storage_frame(table: str, df: pd.DataFrame) -> pd.DataFrame:
    schema, pk = TABLES[table]
    out = df.reindex(columns=[c for c, _ in schema]).copy()
    for col, typ in schema:
        s = out[col]
        if typ == "TS":
            if not pd.api.types.is_datetime64_any_dtype(s):
                out[col] = pd.to_datetime(pd.to_numeric(s, errors="coerce"), unit="s", utc=True)
            elif s.dt.tz is None:
                out[col] = s.dt.tz_localize("UTC")
        elif typ == "DOUBLE":
            out[col] = pd.to_numeric(s, errors="coerce").astype("float64")
        elif typ == "INT":
            out[col] = pd.to_numeric(s, errors="coerce").round().astype("Int64")
        elif typ == "BOOL":
            out[col] = s.astype("boolean")
        else:
            out[col] = s.astype("object").where(s.notna(), None)
    if pk:
        out = out.drop_duplicates(subset=[pk], keep="last")
    return out.reset_index(drop=True)


def epoch_seconds(series: pd.Series) -> pd.Series:
    """Timestamps -> float epoch seconds, independent of the datetime64 resolution (ns/us/ms)."""
    s = pd.to_datetime(series, utc=True)
    return (s - pd.Timestamp(0, tz="UTC")).dt.total_seconds()
