"""Locations for waters.

* CT: real geometry from DEEP's ArcGIS layers (a representative point), set during fetch.
* VA / WA: approximate points from USGS GNIS place names, accepted only when the normalized
  water name AND the county agree, and the match is unambiguous.
* Everything else: no point; the water still shows on the county layer and in the lists.
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

import config

GEO_DIR = config.DATA_DIR / "geo"

# WDFW abbreviations seen in data.wa.gov release_location
WA_ABBR = {
    "lk": "lake", "lks": "lakes", "pd": "pond", "pds": "ponds", "cr": "creek", "res": "reservoir",
    "r": "river", "upr": "upper", "lwr": "lower", "ltl": "little", "prk": "park", "pk": "park",
    "isl": "island", "mtn": "mountain", "mt": "mount", "sl": "slough", "spgs": "springs", "ft": "fort",
    "st": "saint",
}
QUALIFIERS = {"upper", "lower", "little", "big", "north", "south", "east", "west", "middle"}
LAKE_WORDS = {"lake", "lakes", "pond", "ponds", "reservoir", "res", "lk", "lks", "pd", "pds", "impoundment", "pool"}
STREAM_WORDS = {"creek", "river", "run", "branch", "fork", "brook", "cr", "r", "stream", "prong", "canal", "slough"}
# VA parentheticals that describe an event rather than a different place
VA_EVENT = re.compile(r"\((?:[^)]*(?:stocking|kid|event|youth|heritage|only|fishing day)[^)]*)\)", re.I)


def tokens(s: str) -> list[str]:
    s = s.lower().replace("'", "").replace("’", "")
    return re.findall(r"[a-z0-9]+", s)


def canonical_water(state: str, name: str) -> str:
    """Display/grouping name: VA event notes like '(Double stocking)' are not separate waters."""
    if state.lower() == "va":
        name = re.sub(r"\s+", " ", VA_EVENT.sub("", name)).strip()
    return name


def name_keys(state: str, name: str) -> list[str]:
    """Normalized lookup keys for a stocking-site name (most specific first)."""
    n = re.sub(r"\([^)]*\)", " ", name)               # drop county codes / section notes
    n = re.sub(r"\b\d+\.\d+\b|\bT\d+\b|@.*$", " ", n)  # WA river-mile, township codes, '@ site'
    n = n.split(" & ")[0].split(" - ")[0]
    toks = tokens(n)
    if state == "wa":
        toks = [WA_ABBR.get(t, t) for t in toks]
    if not toks:
        return []
    # WDFW puts qualifiers last ("BEAVER LK LTL"); GNIS puts them first ("Little Beaver Lake")
    while len(toks) > 1 and toks[-1] in QUALIFIERS:
        toks = [toks[-1]] + toks[:-1]
    keys = [" ".join(toks)]
    if toks[0] == "lake" and len(toks) > 1:        # "Lake Sammamish" vs "Sammamish Lake"
        keys.append(" ".join(toks[1:] + ["lake"]))
    elif toks[-1] == "lake" and len(toks) > 1:
        keys.append(" ".join(["lake"] + toks[:-1]))
    return keys


def county_key(c: str) -> str:
    """'Augusta County' / 'Augusta' -> 'augusta'; 'City of Roanoke' / 'Roanoke (city)' / 'Roanoke city' -> 'roanoke city'."""
    c = (c or "").strip().lower()
    m = re.match(r"city of (.+)", c)
    if m:
        return m.group(1).strip() + " city"
    c = re.sub(r"\s*\(city\)$", " city", c)
    c = re.sub(r"\s+county$", "", c)
    return re.sub(r"\s+", " ", c).strip()


def water_type(name: str, hint: str = "") -> str:
    h = hint.lower()
    if h.startswith("lake") or h in ("l",):
        return "lake"
    if h.startswith("river") or h in ("r",):
        return "stream"
    toks = set(tokens(name))
    if toks & LAKE_WORDS:
        return "lake"
    if toks & STREAM_WORDS:
        return "stream"
    return ""


@lru_cache(maxsize=None)
def gnis_index(state: str, geo_dir: str = str(GEO_DIR)) -> dict:
    p = Path(geo_dir) / f"gnis_{state}.json"
    if not p.exists():
        return {}
    idx: dict = {}
    for name, cls, county, lat, lon, fid in json.loads(p.read_text())["rows"]:
        for k in name_keys("gnis", name)[:1]:
            idx.setdefault((k, county_key(county)), []).append(
                {"name": name, "class": cls, "lat": lat, "lon": lon, "id": fid})
    return idx


def km(a: tuple, b: tuple) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def match_gnis(state: str, water: str, county: str, geo_dir: str = str(GEO_DIR)) -> dict | None:
    """Return the GNIS feature for (water, county) or None if no unambiguous name+county match."""
    idx = gnis_index(state, geo_dir)
    ck = county_key(county)
    if not idx or not ck:
        return None
    want = water_type(water)
    for k in name_keys(state, water):
        cands = idx.get((k, ck))
        if not cands:
            continue
        if want == "lake":
            typed = [c for c in cands if c["class"] in ("Lake", "Reservoir")]
        elif want == "stream":
            typed = [c for c in cands if c["class"] in ("Stream", "Canal")]
        else:
            typed = cands
        cands = typed or cands
        first = (cands[0]["lat"], cands[0]["lon"])
        if all(km(first, (c["lat"], c["lon"])) < 3 for c in cands):  # same place listed twice
            return cands[0]
        return None  # ambiguous: several same-named waters in one county
    return None


# --------------------------------------------------------------------------- CT geometry

def representative_point(geom: dict | None) -> tuple[float, float] | None:
    """ArcGIS JSON geometry (outSR=4326) -> (lat, lon). Polygons: vertex average of the largest ring;
    polylines: the middle vertex of the longest path; points: the point."""
    if not geom:
        return None
    if "rings" in geom and geom["rings"]:
        ring = max(geom["rings"], key=len)
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        return round(sum(ys) / len(ys), 5), round(sum(xs) / len(xs), 5)
    if "paths" in geom and geom["paths"]:
        path = max(geom["paths"], key=len)
        x, y = path[len(path) // 2][:2]
        return round(y, 5), round(x, 5)
    if "x" in geom and "y" in geom:
        return round(geom["y"], 5), round(geom["x"], 5)
    return None


@lru_cache(maxsize=None)
def counties(state: str, geo_dir: str = str(GEO_DIR)) -> list[dict]:
    p = Path(geo_dir) / f"counties_{state}.json"
    return json.loads(p.read_text())["counties"] if p.exists() else []


def county_centroid(c: dict) -> tuple[float, float]:
    ring = max((poly[0] for poly in c["polys"]), key=len)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return round(sum(ys) / len(ys), 4), round(sum(xs) / len(xs), 4)


# --------------------------------------------------------------------------- agency geometry + resolver

@lru_cache(maxsize=None)
def agency_index(state: str, geo_dir: str = str(GEO_DIR)) -> tuple[dict, dict, str]:
    """(exact-name index, key index, source label) from data/geo/agency_<state>.json."""
    p = Path(geo_dir) / f"agency_{state}.json"
    if not p.exists():
        return {}, {}, ""
    doc = json.loads(p.read_text())
    exact, keyed = {}, {}
    for f in doc.get("features", []):
        ck = county_key(f["county"])
        exact.setdefault((f["name"].strip().lower(), ck), []).append(f)
        for k in name_keys(state, f["name"])[:1]:
            keyed.setdefault((k, ck), []).append(f)
    return exact, keyed, doc.get("label", "agency map")


# precision labels shown to users
EXACT = "agency"          # point taken from the agency's own stocking map, same site name
AGENCY_APPROX = "agency-approx"  # agency map, same water but the section could not be told apart
GNIS = "gnis"             # USGS place-name point for a same-named water in the same county


def locate(state: str, water: str, county: str, geo_dir: str = str(GEO_DIR)) -> dict | None:
    """Best available location for a water, or None. Never guesses across counties."""
    exact, keyed, label = agency_index(state, geo_dir)
    ck = county_key(county)
    hit = exact.get((water.strip().lower(), ck)) or exact.get((canonical_water(state, water).strip().lower(), ck))
    if hit:
        f = hit[0]
        return {"lat": f["lat"], "lon": f["lon"], "precision": EXACT, "kind": f["kind"], "coords": f["coords"],
                "source": label}
    for k in name_keys(state, water):
        cands = keyed.get((k, ck))
        if cands:
            f = max(cands, key=lambda c: sum(map(len, c["coords"])))
            same = all(km((f["lat"], f["lon"]), (c["lat"], c["lon"])) < 25 for c in cands)
            if same:
                prec = EXACT if len(cands) == 1 else AGENCY_APPROX
                return {"lat": f["lat"], "lon": f["lon"], "precision": prec, "kind": f["kind"],
                        "coords": f["coords"] if len(cands) == 1 else [], "source": label}
    g = match_gnis(state, water, county, geo_dir)
    # GNIS stream points sit at the stream's mouth, which we measured up to ~35 km from VA DWR's stocked
    # reaches (median 4 km). Lake/reservoir points were within 0.5 km. So only lakes are accepted.
    if g and g["class"] in ("Lake", "Reservoir"):
        return {"lat": g["lat"], "lon": g["lon"], "precision": GNIS, "kind": "point", "coords": [],
                "source": "USGS GNIS place names", "gnis_name": g["name"], "gnis_id": g["id"], "gnis_class": g["class"]}
    return None


WA_COUNTY_CODE = re.compile(r"\s*\((?:[A-Z]{4})(?:\s*/\s*[A-Z]{4})*\)")


def pretty_name(state: str, name: str) -> str:
    """Readable display name. WDFW's 'BEAVER LK LTL (OKAN)' -> 'Little Beaver Lake'. Other states unchanged."""
    if state.lower() != "wa":
        return name
    n = WA_COUNTY_CODE.sub("", name).strip()
    toks = [WA_ABBR.get(t.lower(), t.lower()) for t in n.split()]
    while len(toks) > 1 and toks[-1] in QUALIFIERS:
        toks = [toks[-1]] + toks[:-1]
    out = []
    for t in toks:
        if re.fullmatch(r"\d+(st|nd|rd|th)", t):
            out.append(t)
        elif re.search(r"\d", t) or "-" in t and len(t) <= 5:
            out.append(t.upper())
        elif t.startswith("(") and len(t) > 1:
            out.append("(" + t[1:].capitalize())
        elif t.startswith("mc") and len(t) > 2:
            out.append("Mc" + t[2:].capitalize())
        elif t in ("of", "the", "and") and out:
            out.append(t)
        else:
            out.append(t.capitalize())
    return " ".join(out) or name
