"""Build the reference layers behind the world map and the India airport explorer.

Writes, into src/holdingpattern/web/static/data/ (and site/data/ when it exists):

  world.json            Natural Earth 1:110m land for the whole world, plus 1:50m land for South Asia
  india/airports.json   every Indian airport with an IATA code or scheduled service, with runway ends
  india/navaids.json    VOR, DME, NDB and TACAN stations in and around India

Sources are public domain: OurAirports (airports, runways, navaids) and Natural Earth (land).
Country borders are left out on purpose: the map shows coastlines only.

    python scripts/make_india_data.py              # downloads the sources (about 20 MB)
    python scripts/make_india_data.py --cache DIR  # reuse files already downloaded into DIR

Needs pandas and shapely.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import urllib.request
from pathlib import Path

import pandas as pd
from shapely.geometry import box, mapping, shape

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src/holdingpattern/web/static/data"
SITE = ROOT / "site/data"

OURAIRPORTS = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/{}.csv"
NATURAL_EARTH = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_{}_land.geojson"
SOUTH_ASIA = (58.0, -2.0, 102.0, 40.0)        # lon/lat box drawn from the 1:50m layer
NEIGHBOUR_NAVAID_BOX = (66.0, 5.0, 98.0, 37.0)


def fetch(url: str, cache: Path) -> Path:
    dest = cache / url.rsplit("/", 1)[-1]
    if not dest.exists():
        print(f"downloading {url}")
        req = urllib.request.Request(url, headers={"User-Agent": "HoldingPattern reference build"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
    return dest


def rings_of(geom, tolerance: float, min_area: float, digits: int) -> list:
    polys = [geom] if geom.geom_type == "Polygon" else list(getattr(geom, "geoms", []))
    out = []
    for poly in polys:
        if poly.geom_type != "Polygon" or poly.is_empty:
            continue
        poly = poly.simplify(tolerance, preserve_topology=True)
        if poly.is_empty or poly.area < min_area:
            continue
        ring = [[round(x, digits), round(y, digits)] for x, y in mapping(poly)["coordinates"][0]]
        if len(ring) >= 4:
            out.append(ring)
    return out


def land_layers(cache: Path) -> dict:
    world = []
    for feat in json.loads(fetch(NATURAL_EARTH.format("110m"), cache).read_text(encoding="utf-8"))["features"]:
        world += rings_of(shape(feat["geometry"]), 0.05, 0.02, 2)
    clip = box(*SOUTH_ASIA)
    detail = []
    for feat in json.loads(fetch(NATURAL_EARTH.format("50m"), cache).read_text(encoding="utf-8"))["features"]:
        g = shape(feat["geometry"])
        if g.intersects(clip):
            detail += rings_of(g.intersection(clip), 0.01, 0.0005, 3)
    return {
        "source": "Natural Earth 1:110m and 1:50m land (public domain). Coastlines only, no borders.",
        "world": world,
        "detail": [{"bbox": list(SOUTH_ASIA), "land": detail}],
    }


def runway_ends(rw: pd.Series, apt: pd.Series) -> dict | None:
    """Runway as two ends. OurAirports leaves coordinates out for some runways; rebuild those from heading and length."""
    le, he = str(rw.le_ident or "").strip(), str(rw.he_ident or "").strip()
    if not le or le == "nan":
        return None
    length_m = float(rw.length_ft) * 0.3048 if pd.notna(rw.length_ft) else 2500.0
    if pd.notna(rw.le_latitude_deg) and pd.notna(rw.he_latitude_deg):
        a = [round(float(rw.le_latitude_deg), 5), round(float(rw.le_longitude_deg), 5)]
        b = [round(float(rw.he_latitude_deg), 5), round(float(rw.he_longitude_deg), 5)]
        approx = False
    else:
        hdg = rw.le_heading_degT
        if pd.isna(hdg):
            digits = "".join(ch for ch in le if ch.isdigit())
            if not digits:
                return None
            hdg = int(digits) * 10 - 1.0       # magnetic variation over India is about -1 to 0 degrees
        hdg = math.radians(float(hdg))
        half = length_m / 2 / 1000
        dlat = half * math.cos(hdg) / 110.57
        dlon = half * math.sin(hdg) / (111.32 * math.cos(math.radians(apt.latitude_deg)))
        a = [round(apt.latitude_deg - dlat, 5), round(apt.longitude_deg - dlon, 5)]
        b = [round(apt.latitude_deg + dlat, 5), round(apt.longitude_deg + dlon, 5)]
        approx = True
    out = {"name": f"{le}/{he}" if he and he != "nan" else le, "a": a, "b": b,
           "len_m": round(length_m), "surface": str(rw.surface) if pd.notna(rw.surface) else None}
    if approx:
        out["approx"] = True
    return out


def airports(cache: Path) -> list:
    a = pd.read_csv(fetch(OURAIRPORTS.format("airports"), cache), keep_default_na=False, na_values=[""])
    r = pd.read_csv(fetch(OURAIRPORTS.format("runways"), cache), keep_default_na=False, na_values=[""])
    a = a[(a.iso_country == "IN") & a.type.isin(["large_airport", "medium_airport", "small_airport"])]
    a = a[a.iata_code.notna() | (a.scheduled_service == "yes") | a.type.isin(["large_airport", "medium_airport"])]
    a = a[a.ident.str.match(r"^V[AEIO][A-Z]{2}$")]          # ICAO-coded Indian airports (VA, VE, VI, VO)
    r = r[(r.closed != 1) & r.airport_ident.isin(set(a.ident))]
    out = []
    for _, ap in a.sort_values("ident").iterrows():
        rws = [x for x in (runway_ends(rw, ap) for _, rw in r[r.airport_ident == ap.ident].iterrows()) if x]
        rws = [x for x in rws if not x["name"].startswith("H")]   # helipads
        out.append({
            "icao": ap.ident, "iata": ap.iata_code if pd.notna(ap.iata_code) else None, "name": ap["name"],
            "city": ap.municipality if pd.notna(ap.municipality) else None,
            "region": ap.iso_region.replace("IN-", "") if pd.notna(ap.iso_region) else None,
            "lat": round(float(ap.latitude_deg), 5), "lon": round(float(ap.longitude_deg), 5),
            "elevation_ft": int(ap.elevation_ft) if pd.notna(ap.elevation_ft) else 0,
            "size": {"large_airport": "L", "medium_airport": "M"}.get(ap.type, "S"),
            "scheduled": ap.scheduled_service == "yes", "runways": rws,
        })
    return out


def navaids(cache: Path) -> list:
    n = pd.read_csv(fetch(OURAIRPORTS.format("navaids"), cache), keep_default_na=False, na_values=[""])
    w, s, e, nn = NEIGHBOUR_NAVAID_BOX
    n = n[(n.latitude_deg.between(s, nn)) & (n.longitude_deg.between(w, e))]
    n = n[n.type.isin(["VOR", "VOR-DME", "VORTAC", "DME", "NDB", "NDB-DME", "TACAN"])]
    out = []
    for _, x in n.sort_values("ident").iterrows():
        f = x.frequency_khz
        freq = None
        if pd.notna(f):
            f = float(f)
            freq = f"{f / 1000:.2f} MHz" if f >= 108000 else f"{f:g} kHz"
        out.append({"id": x.ident, "name": x["name"], "type": x.type, "freq": freq,
                    "lat": round(float(x.latitude_deg), 5), "lon": round(float(x.longitude_deg), 5),
                    "apt": x.associated_airport if pd.notna(x.associated_airport) else None,
                    "country": x.iso_country})
    return out


def write(rel: str, doc) -> None:
    text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False)
    for base in (OUT, SITE):
        if base == SITE and not SITE.exists():
            continue
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    print(f"{rel}: {len(text) / 1024:.0f} KB")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", default=str(ROOT / "build/ref-cache"))
    args = ap.parse_args()
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    write("world.json", land_layers(cache))
    apts = airports(cache)
    write("india/airports.json", {"source": "OurAirports (public domain)", "airports": apts})
    print(f"  {len(apts)} airports, {sum(1 for x in apts if x['runways'])} with runways")
    nav = navaids(cache)
    write("india/navaids.json", {"source": "OurAirports (public domain)", "navaids": nav})
    print(f"  {len(nav)} navaids")


if __name__ == "__main__":
    main()
