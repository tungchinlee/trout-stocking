#!/usr/bin/env python3
"""One-off: build the cached geo reference files in data/geo/ (committed to the repo).

* USGS GNIS Domestic Names, state files (pipe-delimited). Use constraints in the
  FGDC metadata: "None. Acknowledgment of the U.S. Geological Survey would be appreciated".
  Only water features (Lake, Reservoir, Stream, Canal) are kept.
* US Census cartographic boundary counties, 2021 vintage, 1:5,000,000 KML. 2021 is used on
  purpose: it still has Connecticut's 8 counties, which CT DEEP's stocking data uses
  (the 2022+ files switch CT to planning regions).

GNIS is refreshed every other month upstream; rerun this script a few times a year:
    python3 scripts/geo_prep.py            # downloads ~2 MB per GNIS state + ~2 MB Census zip
    python3 scripts/geo_prep.py --from DIR # use already-downloaded files in DIR
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

GEO_DIR = config.DATA_DIR / "geo"
GNIS_URL = "https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/DomesticNames/DomesticNames_{st}_Text.zip"
CENSUS_URL = "https://www2.census.gov/geo/tiger/GENZ2021/kml/cb_2021_us_county_5m.zip"
WATER_CLASSES = {"Lake", "Reservoir", "Stream", "Canal"}
STATE_FIPS = {"va": "51", "wa": "53", "ct": "09"}
STATE_NAMES = {k: v["name"] for k, v in config.STATES.items()}
GNIS_STATES = ["va", "wa"]  # CT gets real geometry from DEEP's ArcGIS layers


def get(url: str, local: Path | None) -> bytes:
    if local and local.exists():
        return local.read_bytes()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fetch  # lazy: reuse polite UA + TLS fallback
    return fetch.http_get(url, timeout=300)


def gnis(st: str, src: Path | None) -> list[list]:
    raw = get(GNIS_URL.format(st=st.upper()), src / f"{st.upper()}.zip" if src else None)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        text = z.read(name).decode("utf-8-sig")
    rows = []
    lines = text.splitlines()
    head = lines[0].split("|")
    ix = {h: i for i, h in enumerate(head)}
    for ln in lines[1:]:
        f = ln.split("|")
        if len(f) < len(head) or f[ix["feature_class"]] not in WATER_CLASSES:
            continue
        if f[ix["state_name"]] != STATE_NAMES[st]:
            continue
        try:
            lat, lon = float(f[ix["prim_lat_dec"]]), float(f[ix["prim_long_dec"]])
        except ValueError:
            continue
        if lat == 0 or lon == 0:
            continue
        rows.append([f[ix["feature_name"]], f[ix["feature_class"]], f[ix["county_name"]], round(lat, 5),
                     round(lon, 5), f[ix["feature_id"]]])
    return rows


def counties(src: Path | None) -> dict[str, list]:
    raw = get(CENSUS_URL, src / "cb_2021_us_county_5m.zip" if src else None)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        kml = z.read(next(n for n in z.namelist() if n.endswith(".kml")))
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    root = ET.fromstring(kml)
    out = {k: [] for k in STATE_FIPS}
    want = {v: k for k, v in STATE_FIPS.items()}
    for pm in root.iter("{http://www.opengis.net/kml/2.2}Placemark"):
        data = {sd.get("name"): sd.text for sd in pm.iter("{http://www.opengis.net/kml/2.2}SimpleData")}
        st = want.get(data.get("STATEFP"))
        if not st:
            continue
        polys = []
        for poly in pm.iter("{http://www.opengis.net/kml/2.2}Polygon"):
            rings = []
            for coords in poly.iterfind(".//k:coordinates", ns):
                pts = []
                for pair in coords.text.split():
                    lon, lat = pair.split(",")[:2]
                    p = [round(float(lon), 3), round(float(lat), 3)]
                    if not pts or pts[-1] != p:
                        pts.append(p)
                if len(pts) >= 4:
                    rings.append(pts)
            if rings:
                polys.append(rings)
        out[st].append({"name": data.get("NAME"), "lsad": data.get("NAMELSAD"), "geoid": data.get("GEOID"),
                        "polys": polys})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", type=Path, help="directory with already-downloaded zips")
    a = ap.parse_args(argv)
    GEO_DIR.mkdir(parents=True, exist_ok=True)
    for st in GNIS_STATES:
        rows = gnis(st, a.src)
        doc = {"source": GNIS_URL.format(st=st.upper()),
               "note": "USGS GNIS Domestic Names, water features only. Public domain; acknowledgment of USGS appreciated.",
               "fields": ["name", "class", "county", "lat", "lon", "feature_id"], "rows": rows}
        (GEO_DIR / f"gnis_{st}.json").write_text(json.dumps(doc, separators=(",", ":")) + "\n")
        print(f"[geo_prep] GNIS {st.upper()}: {len(rows)} water features")
    for st, cs in counties(a.src).items():
        doc = {"source": CENSUS_URL, "note": "US Census Bureau cartographic boundary counties, 2021, 1:5M, rounded to 0.001 deg.",
               "counties": cs}
        (GEO_DIR / f"counties_{st}.json").write_text(json.dumps(doc, separators=(",", ":")) + "\n")
        print(f"[geo_prep] Census counties {st.upper()}: {len(cs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
