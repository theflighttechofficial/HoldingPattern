"""ClickHouse store for the live pipeline (Grafana reads from here).

Tables with a primary key use ReplacingMergeTree so a flight can be re-written as its
analysis is refined; query them with FINAL. Raw positions expire after 30 days.
"""

from __future__ import annotations

import pandas as pd

from .frames import epoch_seconds, to_storage_frame
from .schema import TABLES

CH_TYPES = {
    "TS": "DateTime64(3, 'UTC')", "VARCHAR": "String", "DOUBLE": "Float64", "INT": "Int32", "BOOL": "Bool",
}

ENGINES = {
    "flights": ("ReplacingMergeTree", "flight_id", None, None),
    "events": ("ReplacingMergeTree", "event_id", None, None),
    "predictions": ("ReplacingMergeTree", "flight_id", None, None),
    "metar": ("ReplacingMergeTree", "(station, ts)", None, None),
    "positions": ("MergeTree", "(icao, ts)", "toYYYYMMDD(ts)", "toDateTime(ts) + INTERVAL 30 DAY"),
    "airport_state": ("MergeTree", "ts", "toYYYYMM(ts)", "toDateTime(ts) + INTERVAL 365 DAY"),
}

NOT_NULL = {"flight_id", "event_id", "icao", "ts", "station"}


def ddl(database: str) -> list[str]:
    stmts = [f"CREATE DATABASE IF NOT EXISTS {database}"]
    for table, (schema, _pk) in TABLES.items():
        cols = []
        for c, t in schema:
            typ = CH_TYPES[t]
            cols.append(f"`{c}` {typ if c in NOT_NULL else f'Nullable({typ})'}")
        engine, order, partition, ttl = ENGINES[table]
        stmt = f"CREATE TABLE IF NOT EXISTS {database}.{table} (\n  " + ",\n  ".join(cols) + f"\n) ENGINE = {engine}"
        if partition:
            stmt += f"\nPARTITION BY {partition}"
        stmt += f"\nORDER BY {order}"
        if ttl:
            stmt += f"\nTTL {ttl}"
        stmts.append(stmt)
    return stmts


class ClickHouseStore:
    kind = "clickhouse"

    def __init__(self, host: str, port: int, database: str, user: str = "default", password: str = ""):
        import clickhouse_connect

        self.db = database
        self.client = clickhouse_connect.get_client(host=host, port=port, username=user, password=password)
        self.init()

    def init(self) -> None:
        for stmt in ddl(self.db):
            self.client.command(stmt)
        # tables made by an older version get the columns added since
        for table, (schema, _pk) in TABLES.items():
            for c, t in schema:
                if c not in NOT_NULL:
                    self.client.command(f"ALTER TABLE {self.db}.{table} ADD COLUMN IF NOT EXISTS `{c}` Nullable({CH_TYPES[t]})")

    def write(self, table: str, df: pd.DataFrame | None) -> int:
        if df is None or df.empty:
            return 0
        frame = to_storage_frame(table, df)
        for c in NOT_NULL & set(frame.columns):
            frame = frame[frame[c].notna()]
        self.client.insert_df(f"{self.db}.{table}", frame)
        return len(frame)

    def query(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        return self.client.query_df(sql, parameters=params or {})

    def read(self, table: str, where: str = "", params: dict | None = None) -> pd.DataFrame:
        final = " FINAL" if TABLES[table][1] else ""
        df = self.query(f"SELECT * FROM {self.db}.{table}{final} {where}", params)
        for col, typ in TABLES[table][0]:
            if typ == "TS" and col in df:
                df[col] = epoch_seconds(df[col])
        return df

    def close(self) -> None:
        self.client.close()
