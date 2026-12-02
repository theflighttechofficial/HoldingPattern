import gzip
import json

import pandas as pd
import pytest

from holdingpattern.enrich.metar import decode_metar, metar_frame, wind_components
from holdingpattern.processing.kpi import apply_asma, asma_reference, unimpeded_for
from holdingpattern.sources.history import load_trace_file, region_prefilter, trace_to_frame
from holdingpattern.sources.live import parse_payload


def test_decode_smoke_metar():
    d = decode_metar("VOMM 081530Z 05006KT 1500 FU NSC 27/22 Q1012 NOSIG")
    assert d["wind_dir"] == 50 and d["wind_kt"] == 6
    assert d["vis_m"] == 1500
    assert d["has_smoke_haze"] and d["has_obscuration"] and not d["has_ts"]
    assert d["qnh_hpa"] == 1012 and d["temp_c"] == 27


def test_decode_thunderstorm_metar():
    d = decode_metar("METAR VOMM 071000Z 24015G25KT 3000 TSRA FEW015CB BKN020 25/23 Q1008 TEMPO 1500")
    assert d["gust_kt"] == 25 and d["has_ts"] and d["has_rain"] and d["cb"]
    assert d["ceiling_ft"] == 2000
    assert d["vis_m"] == 3000  # the TEMPO group is ignored


def test_metar_frame_and_wind_components():
    df = metar_frame([(1.0, "VOMM", "VOMM 010000Z 07010KT CAVOK 30/20 Q1010")])
    assert df.loc[0, "vis_m"] == 10000
    head, cross = wind_components(70, 10, 71)
    assert head == pytest.approx(10, abs=0.1) and cross == pytest.approx(0.2, abs=0.2)


def test_asma_reference_fallbacks():
    rows = []
    for i in range(20):
        rows.append({"kind": "arrival", "asma100_s": 1200 + 30 * i, "asma100_sector": "N", "landing_runway": "07", "wake": "M"})
    rows.append({"kind": "arrival", "asma100_s": 2000, "asma100_sector": "S", "landing_runway": "07", "wake": "M"})
    flights = pd.DataFrame(rows)
    ref = asma_reference(flights, 100, q=0.2, min_n=8)
    assert unimpeded_for(ref, "N", "07", "M") == pytest.approx(1200 + 30 * 3.8, abs=1)
    assert unimpeded_for(ref, "S", "07", "M") == pytest.approx(ref["levels"]["all"]["all"])
    out = apply_asma(flights, {100: ref})
    add = out["asma100_add_s"].iloc[:20]
    assert add.iloc[4] == pytest.approx(6, abs=1)   # flights faster than P20 get small negative values
    assert add.median() > 0


def test_trace_parsing(tmp_path):
    obj = {"icao": "800abc", "r": "VT-ABC", "t": "A20N", "dbFlags": 0, "timestamp": 1794096000.0, "trace": [
        [0.0, 12.9, 80.1, "ground", 5.0, 70.0, 0, None, {"flight": "IGO123  ", "squawk": "2341", "category": "A3"}, "adsb_icao", None, None, None, None],
        [10.0, 12.91, 80.11, 1500, 160.0, 71.0, 2, 1200, None, "adsb_icao", 1800, None, 150, None],
        [20.0, 12.92, 80.12, 2500, 170.0, 71.0, 8, 1500, None, "adsb_icao", None, None, None, None],
    ]}
    p = tmp_path / "800abc.json.gz"
    p.write_bytes(gzip.compress(json.dumps(obj).encode()))
    df = trace_to_frame(load_trace_file(p))
    assert list(df["on_ground"]) == [True, False, False]
    assert list(df["callsign"]) == ["IGO123"] * 3          # carried forward
    assert df.loc[1, "new_leg"] and df.loc[1, "alt_baro"] == 1500
    assert pd.isna(df.loc[2, "alt_baro"]) and df.loc[2, "alt_geom"] == 2500  # flag 8: geometric altitude
    assert df.loc[2, "ts"] == 1794096020.0


def test_region_prefilter_matches_points():
    import re

    pat = re.compile(region_prefilter(12.99, 80.17, 260))
    assert pat.search(b'\n[100.5,12.98765,80.12345,1000,')
    assert not pat.search(b'\n[100.5,28.5,77.1,1000,')


def test_live_payload_parsing():
    payload = {"now": 1794200000123, "ac": [
        {"hex": "800ABC", "flight": "IGO5 ", "lat": 13.0, "lon": 80.2, "alt_baro": "ground", "gs": 12.0, "seen_pos": 1.5},
        {"hex": "abc123", "lat": 13.1, "lon": 80.3, "alt_baro": 30000, "baro_rate": -64, "seen_pos": 0.2, "dbFlags": 1},
        {"hex": "nopos"},
    ]}
    rows = parse_payload(payload)
    assert len(rows) == 2
    assert rows[0]["icao"] == "800abc" and rows[0]["on_ground"] and rows[0]["callsign"] == "IGO5"
    assert rows[0]["ts"] == pytest.approx(1794200000.123 - 1.5)
    assert rows[1]["db_flags"] == 1 and rows[1]["vrate"] == -64
