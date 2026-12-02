"""Build the small basemap used by the HTML report (land outline + reference airports).

Run once per airport config; output is committed as src/holdingpattern/report/basemap.json.

    curl -sO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_land.geojson
    python scripts/make_basemap.py ne_10m_land.geojson

Needs shapely (pip install shapely). Natural Earth data is public domain.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
from shapely.geometry import box, mapping, shape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from holdingpattern.config import load_config  # noqa: E402
from holdingpattern.geo import haversine_km  # noqa: E402


def main(land_path: str, half_width_deg: float = 4.6, tolerance: float = 0.0015) -> None:
    cfg = load_config()
    ap = cfg.airport_obj
    bbox = box(ap.lon - half_width_deg, ap.lat - half_width_deg, ap.lon + half_width_deg, ap.lat + half_width_deg)
    rings = []
    for feat in json.loads(Path(land_path).read_text())["features"]:
        geom = shape(feat["geometry"])
        if not geom.intersects(bbox):
            continue
        clipped = geom.intersection(bbox).simplify(tolerance, preserve_topology=True)
        polys = [clipped] if clipped.geom_type == "Polygon" else list(getattr(clipped, "geoms", []))
        for poly in polys:
            if poly.geom_type != "Polygon" or poly.area < 1e-5:
                continue
            rings.append([[round(x, 4), round(y, 4)] for x, y in mapping(poly)["coordinates"][0]])

    airports = pd.read_csv(ROOT / "data/ref/airports.csv")
    airports = airports[airports["type"].isin(["large_airport", "medium_airport"]) & airports["iata_code"].notna()]
    d = haversine_km(airports["latitude_deg"].to_numpy(), airports["longitude_deg"].to_numpy(), ap.lat, ap.lon)
    near = airports[(d < 340) & (airports["ident"] != ap.icao)]
    refs = [{"iata": r.iata_code, "name": r["name"], "lat": round(r.latitude_deg, 4), "lon": round(r.longitude_deg, 4)}
            for _, r in near.iterrows()]
    out = {"source": "Natural Earth 1:10m land (public domain); OurAirports", "land": rings, "airports": refs}
    dest = ROOT / "src/holdingpattern/report/basemap.json"
    dest.write_text(json.dumps(out, separators=(",", ":")))
    print(f"{len(rings)} land rings, {len(refs)} reference airports -> {dest} ({dest.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main(sys.argv[1])
