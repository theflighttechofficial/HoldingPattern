"""METAR weather: a small decoder plus live (aviationweather.gov) and historical (Iowa Mesonet) fetchers.

Both sources return the raw METAR text, so one decoder handles everything and the
pipeline does not depend on either provider's JSON field names.
"""

from __future__ import annotations

import datetime as dt
import io
import re

import pandas as pd

WIND_RE = re.compile(r"^(?P<dir>\d{3}|VRB)(?P<spd>\d{2,3})(?:G(?P<gst>\d{2,3}))?(?P<unit>KT|MPS)$")
VIS_RE = re.compile(r"^(?P<vis>\d{4})(?:NDV)?$")
WX_RE = re.compile(
    r"^(?P<int>[+-]|VC)?(?P<desc>MI|PR|BC|DR|BL|SH|TS|FZ)?"
    r"(?P<ph>(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)+)?$"
)
CLOUD_RE = re.compile(r"^(?P<cov>FEW|SCT|BKN|OVC|VV)(?P<base>\d{3}|///)(?P<type>CB|TCU|///)?$")
TEMP_RE = re.compile(r"^(?P<t>M?\d{2})/(?P<d>M?\d{2})?$")
QNH_RE = re.compile(r"^Q(?P<q>\d{4})$")
TIME_RE = re.compile(r"^\d{6}Z$")
TREND_WORDS = {"NOSIG", "BECMG", "TEMPO", "RMK"}
OBSCURATIONS = ("BR", "FG", "FU", "HZ", "DU", "SA")


def _temp(s: str | None) -> float | None:
    if not s:
        return None
    return -float(s[1:]) if s.startswith("M") else float(s)


def decode_metar(raw: str) -> dict:
    out: dict = {
        "raw": raw.strip(), "wind_dir": None, "wind_kt": None, "gust_kt": None, "vis_m": None,
        "wx": "", "ceiling_ft": None, "cb": False, "temp_c": None, "dew_c": None, "qnh_hpa": None,
    }
    wx: list[str] = []
    tokens = raw.replace("=", " ").split()
    for i, tok in enumerate(tokens):
        if tok in TREND_WORDS:
            break
        if i < 2 or tok in {"METAR", "SPECI", "COR", "AUTO"} or TIME_RE.match(tok):
            continue
        if tok == "CAVOK":
            out["vis_m"] = 10000
            continue
        if m := WIND_RE.match(tok):
            factor = 1.94384 if m["unit"] == "MPS" else 1.0
            out["wind_dir"] = None if m["dir"] == "VRB" else int(m["dir"])
            out["wind_kt"] = round(int(m["spd"]) * factor, 1)
            out["gust_kt"] = round(int(m["gst"]) * factor, 1) if m["gst"] else None
            continue
        if out["vis_m"] is None and (m := VIS_RE.match(tok)):
            out["vis_m"] = int(m["vis"])
            continue
        if m := CLOUD_RE.match(tok):
            if m["type"] == "CB" or m["type"] == "TCU":
                out["cb"] = True
            if m["cov"] in {"BKN", "OVC", "VV"} and m["base"] != "///":
                base = int(m["base"]) * 100
                out["ceiling_ft"] = base if out["ceiling_ft"] is None else min(out["ceiling_ft"], base)
            continue
        if m := TEMP_RE.match(tok):
            out["temp_c"], out["dew_c"] = _temp(m["t"]), _temp(m["d"])
            continue
        if m := QNH_RE.match(tok):
            out["qnh_hpa"] = float(m["q"])
            continue
        if (m := WX_RE.match(tok)) and (m["ph"] or m["desc"]):
            wx.append(tok)
    out["wx"] = " ".join(wx)
    out["has_ts"] = any("TS" in w for w in wx) or out["cb"]
    out["has_rain"] = any("RA" in w or "SH" in w for w in wx)
    out["has_obscuration"] = any(o in w for w in wx for o in OBSCURATIONS)
    out["has_smoke_haze"] = any(("FU" in w or "HZ" in w) for w in wx)
    return out


def metar_frame(records: list[tuple[float, str, str]]) -> pd.DataFrame:
    """records: (epoch_seconds, station, raw_metar)."""
    rows = []
    for ts, station, raw in records:
        d = decode_metar(raw)
        d["ts"] = float(ts)
        d["station"] = station
        rows.append(d)
    cols = ["ts", "station", "raw", "wind_dir", "wind_kt", "gust_kt", "vis_m", "wx", "ceiling_ft", "cb",
            "temp_c", "dew_c", "qnh_hpa", "has_ts", "has_rain", "has_obscuration", "has_smoke_haze"]
    df = pd.DataFrame(rows, columns=cols)
    return df.sort_values("ts").drop_duplicates(["station", "ts"]).reset_index(drop=True)


def fetch_awc(station: str, hours: int, url_template: str, timeout: float = 20.0) -> pd.DataFrame:
    """Latest METARs from aviationweather.gov's data API (JSON; uses obsTime + rawOb)."""
    import httpx

    resp = httpx.get(url_template.format(station=station, hours=hours), timeout=timeout)
    resp.raise_for_status()
    data = resp.json() if resp.content else []
    recs = [(float(m["obsTime"]), station, m["rawOb"]) for m in data if m.get("rawOb") and m.get("obsTime")]
    return metar_frame(recs)


def fetch_iem(station: str, start: dt.date, end: dt.date, base_url: str, timeout: float = 120.0) -> pd.DataFrame:
    """Historical METARs from the Iowa Environmental Mesonet ASOS/METAR archive (global stations)."""
    import httpx

    params = [
        ("station", station), ("data", "metar"),
        ("year1", start.year), ("month1", start.month), ("day1", start.day),
        ("year2", end.year), ("month2", end.month), ("day2", end.day),
        ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("elev", "no"),
        ("missing", "M"), ("trace", "T"), ("direct", "no"), ("report_type", 3), ("report_type", 4),
    ]
    resp = httpx.get(base_url, params=params, timeout=timeout)
    resp.raise_for_status()
    raw = pd.read_csv(io.StringIO(resp.text))
    raw = raw[raw["metar"].notna() & (raw["metar"] != "M")]
    # epoch seconds independent of the datetime64 resolution (pandas 3 parses to us, not ns)
    ts = (pd.to_datetime(raw["valid"], utc=True) - pd.Timestamp(0, tz="UTC")).dt.total_seconds()
    return metar_frame(list(zip(ts, raw["station"], raw["metar"])))


class LiveMetarFeed:
    """The newest METAR from aviationweather.gov, refreshed in a background thread.

    Called with a position time, like ``ml.features.MetarAt``; returns None while nothing has
    been fetched or when the newest report is older than ``max_age_s`` (weather is optional).
    """

    def __init__(self, station: str, url_template: str, refresh_s: float = 600.0, max_age_s: float = 3 * 3600.0):
        self.station, self.url_template = station, url_template
        self.refresh_s, self.max_age_s = refresh_s, max_age_s
        self.row: dict | None = None
        self._thread = None

    def _run(self) -> None:
        import logging
        import time

        log = logging.getLogger(__name__)
        while True:
            try:
                df = fetch_awc(self.station, 3, self.url_template)
                if not df.empty:
                    self.row = df.iloc[-1].to_dict()
            except Exception as exc:  # noqa: BLE001 - keep predicting without weather
                log.warning("METAR fetch failed: %s", exc)
            time.sleep(self.refresh_s)

    def __call__(self, ts: float | None = None) -> dict | None:
        if self._thread is None:
            import threading

            self._thread = threading.Thread(target=self._run, name="metar-feed", daemon=True)
            self._thread.start()
        row = self.row
        if row is None or (ts is not None and ts - float(row["ts"]) > self.max_age_s):
            return None
        return row


def wind_components(wind_dir: float | None, wind_kt: float | None, runway_heading: float | None):
    """(headwind, crosswind) in knots for a runway heading; None when unknown."""
    import math

    if wind_dir is None or wind_kt is None or runway_heading is None or any(
        isinstance(v, float) and math.isnan(v) for v in (wind_dir, wind_kt, runway_heading)
    ):
        return None, None
    ang = math.radians(wind_dir - runway_heading)
    return round(wind_kt * math.cos(ang), 1), round(abs(wind_kt * math.sin(ang)), 1)
