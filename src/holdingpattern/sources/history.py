"""Backfill from adsb.lol open historical data.

adsb.lol publishes one GitHub release per day per readsb instance
(``adsblol/globe_history_<year>``, tags like ``v2026.11.08-planes-readsb-prod-0``).
Each release is a tar archive, split into ~2 GB parts (``.tar.aa``, ``.tar.ab`` ...),
holding one gzip-compressed JSON trace per aircraft (``traces/<xx>/trace_full_<hex>.json``).
Data is licensed ODbL 1.0: credit adsb.lol and keep published derived databases ODbL.

A full day is several GB. Instead of storing it, :func:`backfill_day` streams the tar
straight from GitHub, decompresses each trace in worker processes, and keeps only the
aircraft that came within ``capture_radius_km`` of the airport.
"""

from __future__ import annotations

import datetime as dt
import gzip
import io
import logging
import math
import re
import tarfile
import time
import zlib
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np
import orjson
import pandas as pd
import requests
import urllib3

from ..geo import haversine_km

log = logging.getLogger(__name__)

GITHUB_DOWNLOAD = "https://github.com/{repo}/releases/download/{tag}/{asset}"


# --------------------------------------------------------------------------- release discovery

def release_tag(date: dt.date, instance: str = "prod-0") -> str:
    return f"v{date:%Y.%m.%d}-planes-readsb-{instance}"


def _part_suffixes() -> Iterator[str]:
    letters = "abcdefghijklmnopqrstuvwxyz"
    for a in letters:
        for b in letters:
            yield a + b


def _exists(session: requests.Session, url: str) -> bool:
    resp = session.get(url, headers={"Range": "bytes=0-0"}, stream=True, timeout=60, allow_redirects=True)
    try:
        return resp.status_code in (200, 206)
    finally:
        resp.close()


def release_part_urls(
    date: dt.date,
    instance: str = "prod-0",
    repo_template: str = "adsblol/globe_history_{year}",
    session: requests.Session | None = None,
) -> list[str]:
    session = session or requests.Session()
    repo = repo_template.format(year=date.year)
    tag = release_tag(date, instance)
    urls: list[str] = []
    for suffix in _part_suffixes():
        url = GITHUB_DOWNLOAD.format(repo=repo, tag=tag, asset=f"{tag}.tar.{suffix}")
        if not _exists(session, url):
            break
        urls.append(url)
    if not urls:
        url = GITHUB_DOWNLOAD.format(repo=repo, tag=tag, asset=f"{tag}.tar")
        if _exists(session, url):
            urls.append(url)
    if not urls:
        raise FileNotFoundError(f"no release assets for {tag} in {repo}")
    return urls


# --------------------------------------------------------------------------- streaming download

class ConcatHTTPStream(io.RawIOBase):
    """Read several HTTP bodies back to back as one stream, resuming on dropped connections."""

    def __init__(self, urls: Iterable[str], session: requests.Session, max_retries: int = 6):
        self._urls = list(urls)
        self._session = session
        self._max_retries = max_retries
        self._idx = -1
        self._offset = 0
        self._resp: requests.Response | None = None
        self.bytes_read = 0

    def readable(self) -> bool:
        return True

    def _open(self, idx: int, offset: int) -> None:
        if self._resp is not None:
            self._resp.close()
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        resp = self._session.get(self._urls[idx], headers=headers, stream=True, timeout=120)
        resp.raise_for_status()
        if offset and resp.status_code != 206:
            resp.close()
            raise IOError("server ignored Range header; cannot resume")
        self._resp, self._idx, self._offset = resp, idx, offset

    def readinto(self, buffer) -> int:  # type: ignore[override]
        retries = 0
        while True:
            if self._resp is None:
                if self._idx + 1 >= len(self._urls):
                    return 0
                self._open(self._idx + 1, 0)
            try:
                n = self._resp.raw.readinto(buffer)
            except (requests.RequestException, urllib3.exceptions.HTTPError, OSError) as exc:
                retries += 1
                if retries > self._max_retries:
                    raise
                log.warning("stream error (%s); resuming part %d at byte %d", exc, self._idx, self._offset)
                time.sleep(min(2 ** retries, 30))
                self._open(self._idx, self._offset)
                continue
            if n:
                self._offset += n
                self.bytes_read += n
                return n
            self._resp.close()
            self._resp = None

    def close(self) -> None:
        if self._resp is not None:
            self._resp.close()
            self._resp = None
        super().close()


# --------------------------------------------------------------------------- region filter

def _int_tokens(lo: float, hi: float) -> list[str]:
    """Integer parts as printed in JSON for every value in [lo, hi]."""
    tokens = set()
    for k in range(math.floor(lo), math.floor(hi) + 1):
        tokens.add(str(k) if k >= 0 else "-" + str(abs(k + 1)))
        if k < 0:
            tokens.add(str(k))  # exact negative integers such as -1.0
    return sorted(tokens, key=lambda s: (len(s), s))


def region_prefilter(lat0: float, lon0: float, radius_km: float) -> bytes:
    """Regex (bytes) matching a readsb trace point whose integer lat/lon falls in the region's box."""
    dlat = radius_km / 111.0
    dlon = radius_km / (111.320 * max(math.cos(math.radians(lat0)), 0.05))
    lats = "|".join(_int_tokens(lat0 - dlat, lat0 + dlat))
    lons = "|".join(_int_tokens(lon0 - dlon, lon0 + dlon))
    return rf"\n\[[0-9.]+,(?:{lats})\.[0-9]+,(?:{lons})\.[0-9]+,".encode()


_PATTERN_CACHE: dict[bytes, re.Pattern] = {}


def _scan_batch(batch: list[tuple[str, bytes]], lat0: float, lon0: float, radius_km: float, pattern: bytes):
    pat = _PATTERN_CACHE.get(pattern)
    if pat is None:
        pat = _PATTERN_CACHE[pattern] = re.compile(pattern)
    kept = []
    candidates = 0
    for name, blob in batch:
        text = zlib.decompress(blob, 16 + zlib.MAX_WBITS) if blob[:2] == b"\x1f\x8b" else blob
        if not pat.search(text):
            continue
        candidates += 1
        try:
            obj = orjson.loads(text)
        except orjson.JSONDecodeError:
            continue
        pts = [p for p in obj.get("trace") or () if p[1] is not None and p[2] is not None]
        if not pts:
            continue
        lat = np.fromiter((p[1] for p in pts), float, len(pts))
        lon = np.fromiter((p[2] for p in pts), float, len(pts))
        dist = haversine_km(lat, lon, lat0, lon0)
        inside = int((dist <= radius_km).sum())
        if inside:
            icao = str(obj.get("icao") or Path(name).stem.replace("trace_full_", ""))
            payload = blob if blob[:2] == b"\x1f\x8b" else gzip.compress(blob)
            kept.append((icao, payload, inside, float(dist.min())))
    return len(batch), candidates, kept


def backfill_day(
    date: dt.date,
    out_dir: str | Path,
    lat0: float,
    lon0: float,
    radius_km: float,
    instance: str = "prod-0",
    repo_template: str = "adsblol/globe_history_{year}",
    workers: int = 2,
    batch_bytes: int = 8 << 20,
) -> dict:
    """Stream one day of adsb.lol history and keep traces that enter the region."""
    session = requests.Session()
    urls = release_part_urls(date, instance, repo_template, session)
    day_dir = Path(out_dir) / f"{date:%Y-%m-%d}"
    day_dir.mkdir(parents=True, exist_ok=True)
    pattern = region_prefilter(lat0, lon0, radius_km)
    stream = ConcatHTTPStream(urls, session)
    reader = io.BufferedReader(stream, buffer_size=8 << 20)

    stats = {"date": f"{date:%Y-%m-%d}", "instance": instance, "parts": len(urls), "members": 0,
             "candidates": 0, "kept": 0, "points_in_area": 0, "bytes": 0}
    started = time.monotonic()
    last_log = started
    pending: list[Future] = []

    def drain(block: bool) -> None:
        nonlocal pending
        still = []
        for fut in pending:
            if block or fut.done():
                n, cand, kept = fut.result()
                stats["members"] += n
                stats["candidates"] += cand
                for icao, payload, inside, _mind in kept:
                    (day_dir / f"{icao}.json.gz").write_bytes(payload)
                    stats["kept"] += 1
                    stats["points_in_area"] += inside
            else:
                still.append(fut)
        pending = still

    with ProcessPoolExecutor(max_workers=workers) as pool, tarfile.open(fileobj=reader, mode="r|") as tar:
        batch: list[tuple[str, bytes]] = []
        size = 0
        for member in tar:
            if not member.isfile() or "trace_full_" not in member.name:
                continue
            fh = tar.extractfile(member)
            if fh is None:
                continue
            blob = fh.read()
            batch.append((member.name, blob))
            size += len(blob)
            if size >= batch_bytes:
                pending.append(pool.submit(_scan_batch, batch, lat0, lon0, radius_km, pattern))
                batch, size = [], 0
                while len(pending) >= workers * 3:
                    time.sleep(0.01)
                    drain(block=False)
            now = time.monotonic()
            if now - last_log > 30:
                drain(block=False)
                log.info("%s: %.1f GB streamed, %d traces scanned, %d kept",
                         stats["date"], stream.bytes_read / 1e9, stats["members"], stats["kept"])
                last_log = now
        if batch:
            pending.append(pool.submit(_scan_batch, batch, lat0, lon0, radius_km, pattern))
        drain(block=True)

    stats["bytes"] = stream.bytes_read
    stats["seconds"] = round(time.monotonic() - started, 1)
    (day_dir / "_stats.json").write_bytes(orjson.dumps(stats, option=orjson.OPT_INDENT_2))
    log.info("done %s", stats)
    return stats


# --------------------------------------------------------------------------- trace parsing

def load_trace_file(path: str | Path) -> dict:
    blob = Path(path).read_bytes()
    if blob[:2] == b"\x1f\x8b":
        blob = zlib.decompress(blob, 16 + zlib.MAX_WBITS)
    return orjson.loads(blob)


TRACE_COLUMNS = [
    "ts", "icao", "registration", "typecode", "db_flags", "callsign", "squawk", "emergency", "category",
    "lat", "lon", "alt_baro", "alt_geom", "on_ground", "gs", "track", "vrate", "ias", "source",
    "stale", "new_leg",
]


def trace_to_frame(obj: dict) -> pd.DataFrame:
    """Flatten a readsb ``trace_full`` object into one row per position.

    Point layout: [dt, lat, lon, alt|"ground"|null, gs, track, flags, vrate, details|null,
    source, alt_geom, geom_rate, ias, roll]. ``details`` only appears when something changed,
    so callsign/squawk/category are carried forward.
    """
    t0 = float(obj.get("timestamp") or 0.0)
    icao = str(obj.get("icao", "")).lower()
    reg = obj.get("r")
    typecode = obj.get("t")
    db_flags = int(obj.get("dbFlags") or 0)
    callsign = squawk = emergency = category = None
    rows = []
    for p in obj.get("trace") or ():
        if p[1] is None or p[2] is None:
            continue
        details = p[8] if len(p) > 8 else None
        if isinstance(details, dict):
            fl = details.get("flight")
            if fl and fl.strip():
                callsign = fl.strip()
            squawk = details.get("squawk", squawk)
            emergency = details.get("emergency", emergency)
            category = details.get("category", category)
        flags = int(p[6] or 0) if len(p) > 6 else 0
        alt = p[3]
        on_ground = alt == "ground"
        alt_baro = None
        alt_geom = p[10] if len(p) > 10 else None
        if not on_ground and alt is not None:
            if flags & 8:
                alt_geom = alt if alt_geom is None else alt_geom
            else:
                alt_baro = float(alt)
        rows.append((
            t0 + float(p[0]), icao, reg, typecode, db_flags, callsign, squawk, emergency, category,
            float(p[1]), float(p[2]), alt_baro, None if alt_geom is None else float(alt_geom), on_ground,
            p[4], p[5], p[7] if len(p) > 7 else None, p[12] if len(p) > 12 else None,
            p[9] if len(p) > 9 else None, bool(flags & 1), bool(flags & 2),
        ))
    df = pd.DataFrame.from_records(rows, columns=TRACE_COLUMNS)
    for col in ("alt_baro", "alt_geom", "gs", "track", "vrate", "ias"):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    return df


def iter_day_frames(day_dir: str | Path) -> Iterator[pd.DataFrame]:
    for path in sorted(Path(day_dir).glob("*.json.gz")):
        try:
            yield trace_to_frame(load_trace_file(path))
        except (OSError, orjson.JSONDecodeError, zlib.error) as exc:
            log.warning("skipping %s: %s", path, exc)
