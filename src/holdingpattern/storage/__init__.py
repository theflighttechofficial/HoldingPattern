"""Storage backends: DuckDB (local/batch) and ClickHouse (live)."""

from __future__ import annotations

from ..config import Config


def open_store(kind: str, cfg: Config):
    if kind == "duckdb":
        from .duck import DuckDBStore

        return DuckDBStore(cfg["duckdb"]["path"])
    if kind == "clickhouse":
        from .clickhouse import ClickHouseStore

        c = cfg["clickhouse"]
        return ClickHouseStore(c["host"], int(c["port"]), c["database"], c["user"], c.get("password", ""))
    raise ValueError(f"unknown store {kind!r}")
