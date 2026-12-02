"""Configuration loading.

The YAML file is the single source of truth. Environment variables of the form
``HP_SECTION__KEY=value`` override individual values (double underscore separates
nesting levels), which keeps docker-compose files short.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "config" / "maa.yaml"


@dataclass(frozen=True)
class Runway:
    ident: str
    lat: float
    lon: float
    heading_true: float
    elevation_ft: float
    opposite: str


@dataclass(frozen=True)
class Airport:
    icao: str
    iata: str
    name: str
    lat: float
    lon: float
    elevation_ft: float
    timezone: str
    runways: tuple[Runway, ...]


class Config(dict):
    """Dict with attribute access for top-level sections plus typed helpers."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as exc:  # pragma: no cover - defensive
            raise AttributeError(item) from exc

    @property
    def airport_obj(self) -> Airport:
        a = self["airport"]
        runways = tuple(Runway(**r) for r in a["runways"])
        return Airport(
            icao=a["icao"],
            iata=a["iata"],
            name=a["name"],
            lat=float(a["lat"]),
            lon=float(a["lon"]),
            elevation_ft=float(a["elevation_ft"]),
            timezone=a["timezone"],
            runways=runways,
        )


def _coerce(value: str) -> Any:
    low = value.lower()
    if low in {"true", "false"}:
        return low == "true"
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


def _apply_env_overrides(cfg: dict, environ: dict[str, str]) -> None:
    for key, raw in environ.items():
        if not key.startswith("HP_") or "__" not in key:
            continue
        path = [p.lower() for p in key[3:].split("__")]
        node = cfg
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = _coerce(raw)


def _default_path() -> Path:
    for candidate in (os.environ.get("HP_CONFIG"), Path.cwd() / "config" / "maa.yaml", DEFAULT_CONFIG):
        if candidate and Path(candidate).exists():
            return Path(candidate)
    raise FileNotFoundError("config not found: pass --config or set HP_CONFIG")


def load_config(path: str | Path | None = None, environ: dict[str, str] | None = None) -> Config:
    path = Path(path) if path else _default_path()
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    _apply_env_overrides(data, dict(os.environ if environ is None else environ))
    return Config(data)
