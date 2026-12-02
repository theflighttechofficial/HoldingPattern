#!/usr/bin/env sh
# Refresh reference data from OurAirports (public domain) and keep what HoldingPattern needs.
set -e
cd "$(dirname "$0")/../data/ref"
curl -sSfLo airports_full.csv https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv
curl -sSfLo runways_full.csv https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/runways.csv
python - <<'PY'
import pandas as pd
a = pd.read_csv("airports_full.csv")
a = a[a["type"].isin(["large_airport", "medium_airport"])]
a[["ident", "type", "name", "latitude_deg", "longitude_deg", "iso_country", "iata_code"]].to_csv("airports.csv", index=False)
print(len(a), "airports")
PY
rm airports_full.csv
echo "runways_full.csv kept: copy your airport's runway ends into config/<airport>.yaml"
