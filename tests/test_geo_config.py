import numpy as np
import pytest

from holdingpattern.config import load_config
from holdingpattern.geo import angle_diff, bearing_deg, cross_track_km, destination, haversine_km


def test_haversine_chennai_bengaluru():
    # MAA -> BLR is roughly 290 km great-circle
    d = haversine_km(12.990, 80.169, 13.199, 77.706)
    assert 260 < d < 300


def test_bearing_and_destination_roundtrip():
    lat, lon = destination(12.99, 80.17, 71.0, 50.0)
    assert haversine_km(12.99, 80.17, lat, lon) == pytest.approx(50.0, rel=1e-3)
    assert bearing_deg(12.99, 80.17, lat, lon) == pytest.approx(71.0, abs=0.5)


def test_angle_diff_wraps():
    assert angle_diff(10, 350) == pytest.approx(20)
    assert angle_diff(350, 10) == pytest.approx(-20)
    assert abs(float(angle_diff(180, 0))) == pytest.approx(180)


def test_cross_track_sign():
    right = destination(12.99, 80.17, 160.0, 5.0)  # south-east of a course heading east
    assert cross_track_km(right[0], right[1], 12.99, 80.17, 90.0) > 0


def test_env_override():
    cfg = load_config(environ={"HP_KAFKA__BOOTSTRAP": "redpanda:9092", "HP_HOLDING__MIN_TURN_DEG": "330"})
    assert cfg["kafka"]["bootstrap"] == "redpanda:9092"
    assert cfg["holding"]["min_turn_deg"] == 330


def test_runways_loaded(airport):
    assert {r.ident for r in airport.runways} == {"07", "25", "12", "30"}
    assert np.isclose(airport.lat, 12.99, atol=0.01)
