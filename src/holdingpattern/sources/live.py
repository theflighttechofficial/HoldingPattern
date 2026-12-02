"""Live position sources.

* ``adsblol`` / ``airplaneslive``: community aggregators with an ADSBExchange-v2 style
  ``/v2/point/{lat}/{lon}/{radius_nm}`` endpoint (no key; be polite with the poll rate).
* ``readsb``: your own receiver's ``aircraft.json`` (tar1090 serves it at /data/aircraft.json),
  given as an http(s) URL or a local file path.

Every source yields batches of normalised position dicts with the same keys as
``history.TRACE_COLUMNS``, so live and backfilled data share one processing path.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Iterator

import httpx
import orjson

log = logging.getLogger(__name__)

USER_AGENT = "HoldingPattern/0.1 (+https://github.com/theflighttechofficial)"


def normalize_aircraft(ac: dict, now_s: float) -> dict | None:
    lat, lon = ac.get("lat"), ac.get("lon")
    if lat is None or lon is None or not ac.get("hex"):
        return None
    seen_pos = ac.get("seen_pos", ac.get("seen", 0.0)) or 0.0
    alt = ac.get("alt_baro")
    on_ground = alt == "ground"
    callsign = (ac.get("flight") or "").strip() or None
    return {
        "ts": float(now_s) - float(seen_pos),
        "icao": str(ac["hex"]).lower(),
        "registration": ac.get("r"),
        "typecode": ac.get("t"),
        "db_flags": int(ac.get("dbFlags", 0) or 0),
        "callsign": callsign,
        "squawk": ac.get("squawk"),
        "emergency": ac.get("emergency"),
        "category": ac.get("category"),
        "lat": float(lat),
        "lon": float(lon),
        "alt_baro": None if on_ground or alt is None else float(alt),
        "alt_geom": ac.get("alt_geom"),
        "on_ground": bool(on_ground),
        "gs": ac.get("gs"),
        "track": ac.get("track", ac.get("true_heading")),
        "vrate": ac.get("baro_rate", ac.get("geom_rate")),
        "ias": ac.get("ias"),
        "source": ac.get("type"),
        "stale": False,
        "new_leg": False,
    }


def parse_payload(data: dict, fallback_now: float | None = None) -> list[dict]:
    now = data.get("now") or fallback_now or time.time()
    now_s = now / 1000.0 if now > 1e11 else float(now)  # API: ms, readsb: s
    aircraft = data.get("ac") or data.get("aircraft") or []
    out = []
    for ac in aircraft:
        row = normalize_aircraft(ac, now_s)
        if row is not None and float(ac.get("seen_pos", 0) or 0) < 60:
            out.append(row)
    return out


class Poller:
    """Poll a source at a fixed cadence; yields only positions newer than the last one per aircraft."""

    def __init__(self, url: str, poll_seconds: float, timeout: float = 10.0):
        self.url = url
        self.poll_seconds = float(poll_seconds)
        self._client = None if self._is_file else httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT})
        self._last_ts: dict[str, float] = {}

    @property
    def _is_file(self) -> bool:
        return not self.url.startswith(("http://", "https://"))

    def fetch(self) -> list[dict]:
        if self._is_file:
            data = orjson.loads(Path(self.url.removeprefix("file://")).read_bytes())
        else:
            resp = self._client.get(self.url)
            resp.raise_for_status()
            data = resp.json()
        fresh = []
        for row in parse_payload(data):
            if row["ts"] > self._last_ts.get(row["icao"], 0.0):
                self._last_ts[row["icao"]] = row["ts"]
                fresh.append(row)
        return fresh

    def stream(self) -> Iterator[list[dict]]:
        backoff = self.poll_seconds
        while True:
            started = time.monotonic()
            try:
                batch = self.fetch()
                backoff = self.poll_seconds
                yield batch
            except (httpx.HTTPError, OSError, ValueError) as exc:
                backoff = min(backoff * 2, 120.0)
                log.warning("poll failed (%s); retrying in %.0fs", exc, backoff)
                time.sleep(backoff)
                continue
            time.sleep(max(0.0, self.poll_seconds - (time.monotonic() - started)))


def make_poller(source: str, cfg) -> Poller:
    sc = cfg["sources"][source]
    ap = cfg.airport_obj
    url = sc["url"].format(lat=round(ap.lat, 4), lon=round(ap.lon, 4), radius_nm=sc.get("radius_nm", 120))
    return Poller(url, sc.get("poll_seconds", 5))
