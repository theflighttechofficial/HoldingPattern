"""DuckDB store: a single local file, used for backfills, model training and reports."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from .frames import epoch_seconds, to_storage_frame
from .schema import TABLES, columns

DUCK_TYPES = {"TS": "TIMESTAMPTZ", "VARCHAR": "VARCHAR", "DOUBLE": "DOUBLE", "INT": "INTEGER", "BOOL": "BOOLEAN"}


class DuckDBStore:
    kind = "duckdb"

    def __init__(self, path: str | Path, read_only: bool = False):
        self.path = Path(path)
        if not read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(self.path), read_only=read_only)
        self.con.execute("SET TimeZone='UTC'")
        if not read_only:
            self.init()

    def init(self) -> None:
        for table, (schema, pk) in TABLES.items():
            cols = ", ".join(f"{c} {DUCK_TYPES[t]}" for c, t in schema)
            key = f", PRIMARY KEY ({pk})" if pk else ""
            self.con.execute(f"CREATE TABLE IF NOT EXISTS {table} ({cols}{key})")
            # files made by an older version get the columns added since (new columns are nullable)
            have = {r[0] for r in self.con.execute(f"DESCRIBE {table}").fetchall()}
            for c, t in schema:
                if c not in have:
                    self.con.execute(f"ALTER TABLE {table} ADD COLUMN {c} {DUCK_TYPES[t]}")

    def write(self, table: str, df: pd.DataFrame | None) -> int:
        if df is None or df.empty:
            return 0
        frame = to_storage_frame(table, df)
        cols = ", ".join(columns(table))
        verb = "INSERT OR REPLACE" if TABLES[table][1] else "INSERT"
        self.con.register("_incoming", frame)
        try:
            self.con.execute(f"{verb} INTO {table} ({cols}) SELECT {cols} FROM _incoming")
        finally:
            self.con.unregister("_incoming")
        return len(frame)

    def delete_range(self, table: str, ts_col: str, start: float, end: float) -> None:
        self.con.execute(
            f"DELETE FROM {table} WHERE {ts_col} >= to_timestamp(?) AND {ts_col} < to_timestamp(?)", [start, end]
        )

    def query(self, sql: str, params: list | None = None) -> pd.DataFrame:
        return self.con.execute(sql, params or []).df()

    def read(self, table: str, where: str = "", params: list | None = None) -> pd.DataFrame:
        """Read a table back with timestamps as epoch seconds (the pipeline's working unit)."""
        df = self.query(f"SELECT * FROM {table} {where}", params)
        for col, typ in TABLES[table][0]:
            if typ == "TS" and col in df:
                df[col] = epoch_seconds(df[col])
        return df

    def close(self) -> None:
        self.con.close()
