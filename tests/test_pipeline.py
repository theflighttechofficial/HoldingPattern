"""End-to-end: synthetic arrival with a hold -> analysis -> DuckDB, both batch and streaming."""

import pandas as pd
from synthetic import final_approach, fly, racetrack

from holdingpattern.bus.memory import MemoryBus
from holdingpattern.geo import bearing_deg, destination, haversine_km
from holdingpattern.processing.analyze import analyze_aircraft, results_to_frames
from holdingpattern.processing.stream import StreamProcessor
from holdingpattern.storage.duck import DuckDBStore


def arrival_with_hold(cfg, icao="800abc", callsign="IGO123", t0=1_794_200_000.0):
    """Enter from 120 NM west, hold twice at ~45 NM, route to a 10 NM final for runway 07 and land."""
    start = destination(12.99, 80.169, 262.0, 120 * 1.852)
    hold_fix = destination(12.99, 80.169, 262.0, 45 * 1.852)
    gs = 250.0
    t_to_fix = haversine_km(*start, *hold_fix) / (gs * 1.852) * 3600
    segs = [{"dur": t_to_fix, "gs": gs, "vs": -800}] + [{**s, "gs": 230} for s in racetrack(2)]
    df1, (lat, lon, alt, trk, t) = fly(float(start[0]), float(start[1]), 25000, 82.0, segs, t0=t0,
                                        icao=icao, callsign=callsign)
    # route towards the final approach fix (10 NM on the runway 07 centreline)
    rw = next(r for r in cfg["airport"]["runways"] if r["ident"] == "07")
    faf = destination(rw["lat"], rw["lon"], 251.0, 10 * 1.852)
    brg = float(bearing_deg(lat, lon, *faf))
    turn = ((brg - trk + 540) % 360) - 180
    dist = float(haversine_km(lat, lon, *faf))
    leg_s = dist / (220 * 1.852) * 3600
    segs2 = [{"dur": abs(turn) / 3.0, "turn": 3.0 if turn > 0 else -3.0, "gs": 220},
             {"dur": leg_s, "gs": 220, "vs": -(alt - 3200) / leg_s * 60}]
    df2, (_, _, _, _, t2) = fly(lat, lon, alt, trk, segs2, t0=t, icao=icao, callsign=callsign)
    df3, _ = final_approach(cfg, "07", start_nm=10.0, icao=icao, callsign=callsign, t0=t2)
    return pd.concat([df1, df2, df3], ignore_index=True)


def test_batch_analysis_and_storage(cfg, tmp_path):
    df = arrival_with_hold(cfg)
    results = analyze_aircraft(df, cfg)
    flights, events = results_to_frames(results)
    assert len(flights) == 1
    f = flights.iloc[0]
    assert f["kind"] == "arrival" and f["landing_runway"] == "07"
    assert f["n_holds"] == 1 and f["hold_s"] > 400
    assert f["hold_fuel_kg"] > 0
    assert f["asma100_s"] > f["asma40_s"] > 0

    store = DuckDBStore(tmp_path / "t.duckdb")
    store.write("flights", flights)
    store.write("events", events)
    store.write("flights", flights)  # idempotent upsert
    back = store.read("flights")
    assert len(back) == 1
    assert abs(back.loc[0, "landing_ts"] - f["landing_ts"]) < 1e-3
    assert set(store.read("events")["type"]) == {"hold"}


def test_stream_processor_matches_batch(cfg, tmp_path):
    df = arrival_with_hold(cfg, icao="800def", callsign="AIC456")
    store = DuckDBStore(tmp_path / "s.duckdb")
    bus = MemoryBus()
    proc = StreamProcessor(cfg, store, bus=bus)
    rows = df.astype(object).where(df.notna(), None).to_dict("records")
    for i in range(0, len(rows), 3):
        proc.on_positions(rows[i:i + 3])
    proc.tick(rows[-1]["ts"] + 400)  # >180 s on the ground -> flight closes
    proc.flush()
    msgs = bus.poll_batch()
    assert any(m["type"] == "hold_live" for m in msgs)       # flagged while it happened
    assert any(m.get("type") == "hold" for m in msgs)        # final event after the flight closed
    flights = store.read("flights")
    assert len(flights) == 1 and flights.loc[0, "kind"] == "arrival" and flights.loc[0, "n_holds"] == 1
    state = store.read("airport_state")
    assert not state.empty and state["holding_now"].max() >= 1
    assert not store.read("positions").empty


def test_live_counts_leave_out_the_arrival_being_forecast(cfg, tmp_path):
    """Training subtracts the flight itself from its traffic counts; the live snapshot must do the same."""
    store = DuckDBStore(tmp_path / "x.duckdb")
    proc = StreamProcessor(cfg, store)
    ap = cfg.airport_obj
    for k, icao in enumerate(["800001", "800002", "800003"]):
        proc._ingest({"icao": icao, "callsign": f"IGO{k}00", "ts": 1000.0 + k, "lat": ap.lat + 0.5, "lon": ap.lon,
                      "alt_baro": 9000, "gs": 250, "track": 180, "vrate": -800})
        proc.inbound[icao] = 1000.0
    full, own = proc.snapshot(1003.0), proc.snapshot(1003.0, exclude="800002")
    assert full["airborne_100nm"] == 3 and own["airborne_100nm"] == 2
    assert full["inbound_100nm"] == 3 and own["inbound_100nm"] == 2
