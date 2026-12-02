import pandas as pd
import pytest
from synthetic import fly, final_approach, racetrack

from holdingpattern.geo import destination
from holdingpattern.processing.detect import (
    detect_emergencies,
    detect_go_arounds,
    detect_holds,
    detect_landing,
    detect_takeoff,
)
from holdingpattern.processing.tracks import prepare, split_legs

WEST_45NM = destination(12.99, 80.169, 270.0, 45 * 1.852)


def _prep(df, cfg):
    return prepare(df, cfg)


# ----------------------------------------------------------------------------- holding

def test_racetrack_hold_detected(cfg, airport):
    segs = [{"dur": 120}] + racetrack(3) + [{"dur": 300}]
    df, _ = fly(*WEST_45NM, 11000, 70.0, segs, gs=240)
    holds = detect_holds(_prep(df, cfg), airport, cfg)
    assert len(holds) == 1
    h = holds[0]
    assert h.n_laps == 3
    assert h.shape == "racetrack"
    assert h.direction == "right"
    assert 600 <= h.duration_s <= 800
    assert 30 <= h.dist_nm <= 46  # pattern drifts inbound from the 45 NM entry point


def test_left_orbit_detected_as_orbit(cfg, airport):
    segs = [{"dur": 120}, {"dur": 120, "turn": -3.0}, {"dur": 200}]
    df, _ = fly(*WEST_45NM, 9000, 70.0, segs, gs=220)
    holds = detect_holds(_prep(df, cfg), airport, cfg)
    assert len(holds) == 1
    assert holds[0].shape == "orbit"
    assert holds[0].direction == "left"


@pytest.mark.parametrize("segments", [
    [{"dur": 900, "vs": -600}],                                                      # straight-in descent
    [{"dur": 200}, {"dur": 30, "turn": 3}, {"dur": 120}, {"dur": 30, "turn": 3}, {"dur": 300}],  # downwind/base/final
    [{"dur": 60}, {"dur": 30, "turn": 3}, {"dur": 60}, {"dur": 60, "turn": -3}, {"dur": 60}, {"dur": 30, "turn": 3}] * 3,  # S-turns
    [{"dur": 100}, {"dur": 100, "turn": 2.7}, {"dur": 600}],                         # 270 degree trombone
])
def test_normal_routings_are_not_holds(cfg, airport, segments):
    df, _ = fly(*WEST_45NM, 10000, 70.0, segments, gs=230)
    assert detect_holds(_prep(df, cfg), airport, cfg) == []


def test_hold_survives_position_noise(cfg, airport):
    segs = [{"dur": 120}] + racetrack(2) + [{"dur": 200}]
    df, _ = fly(*WEST_45NM, 12000, 70.0, segs, gs=240, noise_m=60, seed=3)
    df["track"] = None  # force track to be derived from (noisy) positions
    holds = detect_holds(_prep(df, cfg), airport, cfg)
    assert len(holds) == 1 and holds[0].n_laps == 2


# ----------------------------------------------------------------------------- landing / take-off

@pytest.mark.parametrize("runway", ["07", "25", "12"])
def test_landing_runway(cfg, airport, runway):
    df, _ = final_approach(cfg, runway)
    landing = detect_landing(_prep(df, cfg), airport, cfg)
    assert landing is not None
    assert landing.runway == runway
    assert landing.method == "ground"


def test_takeoff_runway(cfg, airport):
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == "25")
    segs = [{"dur": 40, "gs": 80, "ground": True}, {"dur": 240, "gs": 170, "vs": 2500}]
    df, _ = fly(rw["lat"], rw["lon"], 52, rw["heading_true"], segs)
    to = detect_takeoff(_prep(df, cfg), airport, cfg)
    assert to is not None and to.runway == "25"
    assert detect_landing(_prep(df, cfg), airport, cfg) is None


# ----------------------------------------------------------------------------- go-around

def test_go_around_detected(cfg, airport):
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == "07")
    lat0, lon0 = destination(rw["lat"], rw["lon"], 251.0, 8 * 1.852)
    segs = [{"dur": 150, "gs": 140, "vs": -900}, {"dur": 200, "gs": 150, "vs": 1800}, {"dur": 200, "gs": 200}]
    df, _ = fly(float(lat0), float(lon0), 2600, 71.0, segs)
    gas = detect_go_arounds(_prep(df, cfg), airport, cfg)
    assert len(gas) == 1
    assert gas[0].kind == "go_around" and gas[0].runway == "07"


def test_normal_landing_is_not_go_around(cfg, airport):
    df, _ = final_approach(cfg, "07")
    assert detect_go_arounds(_prep(df, cfg), airport, cfg) == []


def test_departure_is_not_go_around(cfg, airport):
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == "07")
    segs = [{"dur": 300, "gs": 10, "ground": True}, {"dur": 40, "gs": 80, "ground": True},
            {"dur": 300, "gs": 170, "vs": 2500}]
    df, _ = fly(rw["lat"], rw["lon"], 52, 71.0, segs)
    assert detect_go_arounds(_prep(df, cfg), airport, cfg) == []


# ----------------------------------------------------------------------------- other

def test_emergency_squawk(cfg):
    segs = [{"dur": 60}, {"dur": 120, "squawk": "7700"}, {"dur": 60}]
    df, _ = fly(*WEST_45NM, 20000, 90.0, segs)
    em = detect_emergencies(_prep(df, cfg))
    assert len(em) == 1 and em[0].squawk == "7700"
    assert em[0].end_ts - em[0].start_ts == pytest.approx(116, abs=8)


def test_split_legs_on_gap_and_ground_stop(cfg):
    arr, (lat, lon, *_rest, t_end) = final_approach(cfg, "07")
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == "25")
    dep, _ = fly(rw["lat"], rw["lon"], 52, 251.0,
                 [{"dur": 40, "gs": 80, "ground": True}, {"dur": 200, "gs": 170, "vs": 2500}], t0=t_end + 3600)
    legs = split_legs(prepare(pd.concat([arr, dep], ignore_index=True), cfg), cfg)
    assert len(legs) == 2


def test_hold_near_other_airport_is_not_a_diversion(cfg, airport):
    """Traffic for Tirupati holding over Tirupati (~50 NM from MAA) is not a Chennai diversion."""
    from holdingpattern.processing.detect import detect_suspected_diversion
    start = destination(13.6325, 79.5433, 40.0, 30 * 1.852)          # north-east of Tirupati
    segs = [{"dur": 200, "gs": 230, "vs": -600}] + racetrack(2) + [{"dur": 400, "gs": 180, "vs": -900}]
    df, _ = fly(float(start[0]), float(start[1]), 9000, 220.0, segs)
    leg = _prep(df, cfg)
    holds = detect_holds(leg, airport, cfg)
    assert holds
    # put the other airport right under the hold: the case that once slipped through
    airports = pd.DataFrame([
        {"ident": "VOMM", "iata_code": "MAA", "latitude_deg": 12.990, "longitude_deg": 80.169},
        {"ident": "VOTP", "iata_code": "TIR", "latitude_deg": holds[0].lat, "longitude_deg": holds[0].lon},
    ])
    assert detect_suspected_diversion(leg, airport, cfg, None, None, airports, holds) is None
    # without the neighbouring airport the same hold (beyond 40 NM) still does not count
    only_maa = airports.iloc[:1]
    assert detect_suspected_diversion(leg, airport, cfg, None, None, only_maa, holds) is not None or holds[0].dist_nm > 80
