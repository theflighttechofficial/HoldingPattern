"""Table schemas shared by the DuckDB and ClickHouse stores.

Timestamps travel through the pipeline as epoch seconds (float) and are converted to
proper timestamp columns at write time. Logical types: TS, VARCHAR, DOUBLE, INT, BOOL.
"""

from __future__ import annotations

FLIGHTS = [
    ("flight_id", "VARCHAR"), ("icao", "VARCHAR"), ("callsign", "VARCHAR"), ("airline", "VARCHAR"),
    ("registration", "VARCHAR"), ("typecode", "VARCHAR"), ("wake", "VARCHAR"), ("kind", "VARCHAR"),
    ("first_ts", "TS"), ("last_ts", "TS"), ("min_dist_nm", "DOUBLE"),
    ("landing_ts", "TS"), ("landing_runway", "VARCHAR"), ("landing_method", "VARCHAR"),
    ("takeoff_ts", "TS"), ("takeoff_runway", "VARCHAR"),
    ("t_in40", "TS"), ("t_out40", "TS"), ("t_in100", "TS"), ("t_out100", "TS"),
    ("asma40_entry_ts", "TS"), ("asma40_sector", "VARCHAR"), ("asma40_s", "DOUBLE"),
    ("asma40_unimpeded_s", "DOUBLE"), ("asma40_add_s", "DOUBLE"),
    ("asma100_entry_ts", "TS"), ("asma100_sector", "VARCHAR"), ("asma100_s", "DOUBLE"),
    ("asma100_unimpeded_s", "DOUBLE"), ("asma100_add_s", "DOUBLE"),
    ("n_holds", "INT"), ("hold_s", "DOUBLE"), ("hold_fuel_kg", "DOUBLE"), ("hold_co2_kg", "DOUBLE"),
    ("n_go_arounds", "INT"), ("diverted", "BOOL"), ("diverted_to", "VARCHAR"), ("n_emergencies", "INT"),
    ("n_points", "INT"), ("source", "VARCHAR"),
]

EVENTS = [
    ("event_id", "VARCHAR"), ("flight_id", "VARCHAR"), ("icao", "VARCHAR"), ("callsign", "VARCHAR"),
    ("airline", "VARCHAR"), ("typecode", "VARCHAR"), ("type", "VARCHAR"),
    ("start_ts", "TS"), ("end_ts", "TS"), ("duration_s", "DOUBLE"),
    ("lat", "DOUBLE"), ("lon", "DOUBLE"), ("alt_ft", "DOUBLE"), ("dist_nm", "DOUBLE"), ("runway", "VARCHAR"),
    ("fuel_kg", "DOUBLE"), ("co2_kg", "DOUBLE"), ("details", "VARCHAR"),
]

POSITIONS = [
    ("ts", "TS"), ("icao", "VARCHAR"), ("callsign", "VARCHAR"), ("lat", "DOUBLE"), ("lon", "DOUBLE"),
    ("alt_ft", "DOUBLE"), ("gs", "DOUBLE"), ("track", "DOUBLE"), ("vrate", "DOUBLE"), ("on_ground", "BOOL"),
    ("squawk", "VARCHAR"), ("dist_nm", "DOUBLE"),
]

METAR = [
    ("ts", "TS"), ("station", "VARCHAR"), ("raw", "VARCHAR"), ("wind_dir", "DOUBLE"), ("wind_kt", "DOUBLE"),
    ("gust_kt", "DOUBLE"), ("vis_m", "DOUBLE"), ("wx", "VARCHAR"), ("ceiling_ft", "DOUBLE"), ("cb", "BOOL"),
    ("temp_c", "DOUBLE"), ("dew_c", "DOUBLE"), ("qnh_hpa", "DOUBLE"), ("has_ts", "BOOL"), ("has_rain", "BOOL"),
    ("has_obscuration", "BOOL"), ("has_smoke_haze", "BOOL"),
]

AIRPORT_STATE = [
    ("ts", "TS"), ("airborne_100nm", "INT"), ("airborne_40nm", "INT"), ("inbound_100nm", "INT"),
    ("holding_now", "INT"), ("arrivals_60m", "INT"), ("departures_60m", "INT"), ("arr_runway", "VARCHAR"),
]

PREDICTIONS = [
    ("flight_id", "VARCHAR"), ("icao", "VARCHAR"), ("callsign", "VARCHAR"), ("ts", "TS"),
    ("model_version", "VARCHAR"), ("pred_hold_min", "DOUBLE"), ("pred_hold_prob", "DOUBLE"),
    ("pred_asma_add_min", "DOUBLE"), ("features", "VARCHAR"),
    # the forecast range, expected holding fuel/CO2 and the top reasons (JSON list); pred_hold_min is
    # the expected holding minutes (chance of holding x minutes if it holds)
    ("pred_p10_min", "DOUBLE"), ("pred_p90_min", "DOUBLE"), ("pred_fuel_kg", "DOUBLE"), ("pred_co2_kg", "DOUBLE"),
    ("typecode", "VARCHAR"), ("reasons", "VARCHAR"),
    # the turnaround forecast: expected landing, minutes on the ground, chance it takes off again within
    # 6 hours, and the expected next take-off from this airport
    ("pred_eta_ts", "TS"), ("pred_turn_min", "DOUBLE"), ("pred_depart_prob", "DOUBLE"), ("pred_next_takeoff_ts", "TS"),
]

TABLES = {
    "flights": (FLIGHTS, "flight_id"),
    "events": (EVENTS, "event_id"),
    "positions": (POSITIONS, None),
    "metar": (METAR, None),
    "airport_state": (AIRPORT_STATE, None),
    "predictions": (PREDICTIONS, "flight_id"),
}


def columns(table: str) -> list[str]:
    return [c for c, _ in TABLES[table][0]]


def ts_columns(table: str) -> list[str]:
    return [c for c, t in TABLES[table][0] if t == "TS"]
