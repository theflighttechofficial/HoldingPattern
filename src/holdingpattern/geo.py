"""Small, vectorised geodesy helpers (spherical earth; accurate to well under 0.5% at these ranges)."""

from __future__ import annotations

import numpy as np

EARTH_RADIUS_KM = 6371.0088
KM_PER_NM = 1.852
FT_PER_M = 3.28084


def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing from point 1 to point 2, degrees in [0, 360)."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    dlon = lon2 - lon1
    x = np.sin(dlon) * np.cos(lat2)
    y = np.cos(lat1) * np.sin(lat2) - np.sin(lat1) * np.cos(lat2) * np.cos(dlon)
    return (np.degrees(np.arctan2(x, y)) + 360.0) % 360.0


def angle_diff(a, b):
    """Signed smallest difference a - b in degrees, in (-180, 180]."""
    d = (np.asarray(a, dtype=float) - np.asarray(b, dtype=float) + 180.0) % 360.0 - 180.0
    return np.where(d == -180.0, 180.0, d)


def unwrap_deg(angles):
    return np.degrees(np.unwrap(np.radians(np.asarray(angles, dtype=float))))


def destination(lat, lon, bearing, dist_km):
    """Point reached from (lat, lon) after travelling dist_km on the given initial bearing."""
    lat1, lon1, brg = map(np.radians, (lat, lon, bearing))
    d = np.asarray(dist_km, dtype=float) / EARTH_RADIUS_KM
    lat2 = np.arcsin(np.sin(lat1) * np.cos(d) + np.cos(lat1) * np.sin(d) * np.cos(brg))
    lon2 = lon1 + np.arctan2(np.sin(brg) * np.sin(d) * np.cos(lat1), np.cos(d) - np.sin(lat1) * np.sin(lat2))
    return np.degrees(lat2), (np.degrees(lon2) + 540.0) % 360.0 - 180.0


def local_xy_km(lat, lon, lat0, lon0):
    """Equirectangular projection around (lat0, lon0); fine for a few hundred km."""
    x = np.radians(np.asarray(lon, dtype=float) - lon0) * np.cos(np.radians(lat0)) * EARTH_RADIUS_KM
    y = np.radians(np.asarray(lat, dtype=float) - lat0) * EARTH_RADIUS_KM
    return x, y


def cross_track_km(lat, lon, lat1, lon1, course_deg):
    """Signed distance of points from the great circle through (lat1, lon1) with the given course.

    Positive values are to the right of the course.
    """
    d13 = haversine_km(lat1, lon1, lat, lon) / EARTH_RADIUS_KM
    t13 = np.radians(bearing_deg(lat1, lon1, lat, lon))
    t12 = np.radians(course_deg)
    return np.arcsin(np.clip(np.sin(d13) * np.sin(t13 - t12), -1.0, 1.0)) * EARTH_RADIUS_KM


def along_track_km(lat, lon, lat1, lon1, course_deg):
    """Distance along the course from (lat1, lon1) to the foot of the perpendicular (negative = behind)."""
    d13 = haversine_km(lat1, lon1, lat, lon) / EARTH_RADIUS_KM
    t13 = np.radians(bearing_deg(lat1, lon1, lat, lon))
    t12 = np.radians(course_deg)
    xt = np.arcsin(np.clip(np.sin(d13) * np.sin(t13 - t12), -1.0, 1.0))
    at = np.arccos(np.clip(np.cos(d13) / np.maximum(np.cos(xt), 1e-12), -1.0, 1.0))
    sign = np.sign(np.cos(t13 - t12))
    return sign * at * EARTH_RADIUS_KM


def bbox_diagonal_km(lat, lon):
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    if lat.size == 0:
        return 0.0
    return float(haversine_km(lat.min(), lon.min(), lat.max(), lon.max()))
