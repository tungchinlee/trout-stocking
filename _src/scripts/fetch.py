#!/usr/bin/env python3
"""Fetch official stocking data and write normalized data/<state>.json.

One HTTP request per source per run (CT uses two layers, so two requests).
Parsers are pure functions so tests can run them on saved fixtures.

Usage:
    python scripts/fetch.py                 # all states, default window
    python scripts/fetch.py --state va      # one state
    python scripts/fetch.py --days 400      # initial backfill
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

DEFAULT_DAYS = 45


class SchemaError(RuntimeError):
    """The source responded but no longer looks like what the parser expects."""


# --------------------------------------------------------------------------- helpers

def http_get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status} for {url}")
            return resp.read()
    except urllib.error.URLError as exc:
        # Some Python installs (e.g. python.org macOS builds) don't see the OS trust store.
        # Retry once with curl, which uses the system store and still verifies TLS.
        if not isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError) or not shutil.which("curl"):
            raise
        res = subprocess.run(["curl", "-sS", "--fail", "-m", str(timeout), "-A", config.USER_AGENT, url],
                             capture_output=True)
        if res.returncode != 0:
            raise RuntimeError(f"curl failed for {url}: {res.stderr.decode(errors='replace')[:200]}")
        return res.stdout


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(s or "")).strip()


def make_entry(state: str, water: str, county: str, species: list[str], date: str,
               quantity: int | None, source_url: str, **extra) -> dict:
    water, county = clean(water), clean(county)
    species = [clean(s) for s in species if clean(s)]
    key = "|".join([state, water.lower(), county.lower(), date, ",".join(sorted(species)).lower(),
                    str(quantity or ""), str(extra.get("facility", "")).lower()])
    entry = {
        "id": hashlib.sha1(key.encode()).hexdigest()[:16],
        "state": state.upper(),
        "water": water,
        "county": county,
        "species": species,
        "date": date,
        "quantity": quantity,
        "source_url": source_url,
    }
    entry.update({k: v for k, v in extra.items() if v not in (None, "")})
    return entry


# --------------------------------------------------------------------------- Virginia

VA_URL = config.STATES["va"]["source_page"]


def va_url(start: dt.date, end: dt.date) -> str:
    q = urllib.parse.urlencode({"start_date": start.strftime("%m/%d/%Y"), "end_date": end.strftime("%m/%d/%Y")})
    return f"{VA_URL}?{q}"


class _VATableParser(HTMLParser):
    """Collects rows of <table id="stocking-table"> as lists of cells.

    Each cell keeps: plain text without <span class="stream_metadata"> and bracketed links,
    the metadata text, and <li> items.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_table = False
        self.depth = 0
        self.rows: list[list[dict]] = []
        self.headers: list[str] = []
        self._row = None
        self._cell = None
        self._in_th = False
        self._th_text = ""
        self._span_meta = 0
        self._li = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table" and a.get("id") == "stocking-table":
            self.in_table = True
            self.depth = 1
            return
        if not self.in_table:
            return
        if tag == "table":
            self.depth += 1
        elif tag == "tr":
            self._row = []
        elif tag == "th":
            self._in_th, self._th_text = True, ""
        elif tag == "td" and self._row is not None:
            self._cell = {"class": a.get("class", ""), "text": "", "meta": "", "items": [], "links": []}
        elif tag == "span" and self._cell is not None and "stream_metadata" in (a.get("class") or ""):
            self._span_meta += 1
        elif tag == "li" and self._cell is not None:
            self._li = ""
        elif tag == "a" and self._cell is not None:
            self._cell["links"].append(a.get("href", ""))

    def handle_endtag(self, tag):
        if not self.in_table:
            return
        if tag == "table":
            self.depth -= 1
            if self.depth == 0:
                self.in_table = False
        elif tag == "th":
            self._in_th = False
            self.headers.append(clean(self._th_text))
        elif tag == "td" and self._cell is not None:
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
        elif tag == "span" and self._span_meta:
            self._span_meta -= 1
        elif tag == "li" and self._li is not None:
            self._cell["items"].append(clean(self._li))
            self._li = None

    def handle_data(self, data):
        if not self.in_table:
            return
        if self._in_th:
            self._th_text += data
        elif self._cell is not None:
            if self._li is not None:
                self._li += data
            elif self._span_meta:
                self._cell["meta"] += data
            else:
                self._cell["text"] += data


VA_EXPECTED_HEADERS = ["Date", "County", "Waterbody", "Category", "Species Stocked"]


def parse_va(page: str, source_url: str = VA_URL) -> list[dict]:
    p = _VATableParser()
    p.feed(page)
    if p.headers[:5] != VA_EXPECTED_HEADERS:
        raise SchemaError(f"VA table headers changed: {p.headers!r}")
    out = []
    for row in p.rows:
        if len(row) < 5:
            continue
        if clean(row[1]["text"]).lower() == "statewide" or "no stockings" in clean(row[2]["text"]).lower():
            continue  # banner rows like "No Stockings Today", not a stocking
        date = dt.datetime.strptime(clean(row[0]["text"]), "%B %d, %Y").date().isoformat()
        water = clean(row[2]["text"])
        # "Pedlar River (Upper) [Heritage Day Water]" -> keep the name, move tags to notes
        tags = re.findall(r"\[([^\]]*)\]", water)
        water = clean(re.sub(r"\[[^\]]*\]", "", water))
        meta = clean(row[2]["meta"]).strip("[]")
        notes = [t for t in tags if t] + ([meta] if meta else [])
        species = row[4]["items"] or [clean(row[4]["text"])]
        out.append(make_entry("va", water, clean(row[1]["text"]), species, date, None, source_url,
                              category=clean(row[3]["text"]), notes="; ".join(notes)))
    return out


def fetch_va(days: int) -> tuple[list[dict], dict]:
    today = dt.date.today()
    url = va_url(today - dt.timedelta(days=days), today)
    page = http_get(url).decode("utf-8", errors="replace")
    entries = parse_va(page, VA_URL)
    return entries, {"window_start": (today - dt.timedelta(days=days)).isoformat(), "requests": 1}


# --------------------------------------------------------------------------- Washington

WA_API = "https://data.wa.gov/resource/6fex-3r7d.json"
WA_SPECIES = {
    "rainbow": "Rainbow Trout", "cutthroat": "Cutthroat Trout", "brown": "Brown Trout",
    "eastern brook": "Brook Trout", "brook": "Brook Trout", "tiger trout": "Tiger Trout",
    "golden": "Golden Trout", "kokanee": "Kokanee", "steelhead": "Steelhead",
    "westslope cutthroat": "Westslope Cutthroat Trout", "lahontan cutthroat": "Lahontan Cutthroat Trout",
}
WA_REQUIRED = {"release_start_date", "release_location", "county", "species", "number_released"}


def wa_url(since: dt.date) -> str:
    q = {
        "$where": f"species_type='Trout/Kokanee' AND release_start_date >= '{since.isoformat()}'",
        "$order": "release_start_date DESC",
        "$limit": "50000",
    }
    return WA_API + "?" + urllib.parse.urlencode(q)


def wa_species(raw: str) -> str:
    r = clean(raw)
    k = r.lower()
    if k in WA_SPECIES:
        return WA_SPECIES[k]
    if k.endswith(" trout") and k[:-6] in WA_SPECIES:  # "Eastern Brook Trout" -> "Brook Trout"
        return WA_SPECIES[k[:-6]]
    return r


def parse_wa(rows: list[dict], source_url: str = config.STATES["wa"]["source_page"]) -> list[dict]:
    if not isinstance(rows, list):
        raise SchemaError(f"WA response is not a list: {str(rows)[:200]}")
    if rows and not WA_REQUIRED.issubset(rows[0].keys()):
        raise SchemaError(f"WA columns changed: missing {WA_REQUIRED - set(rows[0].keys())}")
    out = []
    seen: dict[str, int] = {}
    for r in rows:
        date = (r.get("release_start_date") or "")[:10]
        if not re.match(r"\d{4}-\d{2}-\d{2}$", date):
            continue
        try:
            qty = int(float(r.get("number_released") or 0)) or None
        except ValueError:
            qty = None
        species = wa_species(r.get("species", ""))
        e = make_entry("wa", r.get("release_location", ""), r.get("county", ""), [species], date, qty,
                       source_url, facility=clean(r.get("facility")),
                       fish_per_lb=clean(r.get("number_of_fish_per_pound")),
                       lifestage=clean(r.get("lifestage")))
        # WDFW lists each release as its own row; identical rows are separate plants, so keep them all.
        n = seen.get(e["id"], 0)
        seen[e["id"]] = n + 1
        if n:
            e["id"] = hashlib.sha1(f"{e['id']}#{n}".encode()).hexdigest()[:16]
        out.append(e)
    return out


def fetch_wa(days: int) -> tuple[list[dict], dict]:
    since = dt.date.today() - dt.timedelta(days=days)
    rows = json.loads(http_get(wa_url(since)))
    return parse_wa(rows), {"window_start": since.isoformat(), "requests": 1}


# --------------------------------------------------------------------------- Connecticut

CT_SERVICE = "https://services1.arcgis.com/FjPcSmEFuDYlIdKC/arcgis/rest/services"
CT_LAYERS = {"Connecticut_Stocked_Streams": "STREAMS_WATERBODY", "Connecticut_Stocked_Lakes": "LAKES_WATERBODY"}
CT_FIELDS = ["STOCKING_TABLE_NAME", "STOCKING_TABLE_ACTIVE_SITE", "STOCKING_TABLE_STOCKDATE",
             "STOCKING_TABLE_COUNTY", "STOCKING_TABLE_TOWN", "STOCKING_TABLE_MGT", "STOCKING_TABLE_WB_TYPE"]


def ct_url(layer: str) -> str:
    q = {"where": "STOCKING_TABLE_STOCKDATE IS NOT NULL", "outFields": ",".join([CT_LAYERS[layer]] + CT_FIELDS),
         "returnGeometry": "true", "outSR": "4326", "maxAllowableOffset": "0.0005", "geometryPrecision": "5",
         "orderByFields": "STOCKING_TABLE_STOCKDATE DESC", "resultRecordCount": "2000", "f": "json"}
    return f"{CT_SERVICE}/{layer}/FeatureServer/0/query?" + urllib.parse.urlencode(q)


def parse_ct(payload: dict, source_url: str = config.STATES["ct"]["map_page"]) -> list[dict]:
    if "error" in payload:
        raise SchemaError(f"CT ArcGIS error: {payload['error']}")
    feats = payload.get("features")
    if feats is None:
        raise SchemaError("CT response has no 'features'")
    out = []
    for f in feats:
        a = f.get("attributes", {})
        if "STOCKING_TABLE_STOCKDATE" not in a or "STOCKING_TABLE_NAME" not in a:
            raise SchemaError(f"CT fields changed: {sorted(a)}")
        ms = a.get("STOCKING_TABLE_STOCKDATE")
        if ms is None or (a.get("STOCKING_TABLE_ACTIVE_SITE") or "").strip().upper() == "N":
            continue
        date = dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc).date().isoformat()
        wb = (a.get("STOCKING_TABLE_WB_TYPE") or "").strip().upper()
        out.append(make_entry("ct", a.get("STOCKING_TABLE_NAME") or "", a.get("STOCKING_TABLE_COUNTY") or "",
                              ["Trout (species not listed)"], date, None, source_url,
                              town=clean(a.get("STOCKING_TABLE_TOWN")),
                              category=clean(a.get("STOCKING_TABLE_MGT")),
                              water_type={"R": "River/stream", "L": "Lake/pond"}.get(wb, wb)))
    return out


def fetch_ct(days: int) -> tuple[list[dict], dict]:
    entries, shapes = [], []
    for i, layer in enumerate(CT_LAYERS):
        if i:
            time.sleep(2)
        payload = json.loads(http_get(ct_url(layer)))
        entries += parse_ct(payload)
        shapes += arcgis_shapes(payload, "STOCKING_TABLE_NAME", "STOCKING_TABLE_COUNTY")
    geometry = {"source": f"{CT_SERVICE}/{{Connecticut_Stocked_Streams,Connecticut_Stocked_Lakes}}/FeatureServer/0",
                "label": "CT DEEP trout stocking map", "features": merge_shapes(shapes)}
    return entries, {"window_start": None, "requests": len(CT_LAYERS), "geometry": geometry}


# --------------------------------------------------------------------------- agency geometry (maps)

def _latlon(coords: list) -> list:
    return [[round(p[1], 5), round(p[0], 5)] for p in coords]


def arcgis_shapes(payload: dict, name_field: str, county_field: str) -> list[dict]:
    """ArcGIS JSON features (outSR=4326) -> [{name, county, kind, lat, lon, coords}] with coords in [lat, lon]."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import geo
    out = []
    for f in payload.get("features") or []:
        a, g = f.get("attributes", {}), f.get("geometry")
        pt = geo.representative_point(g)
        if not pt:
            continue
        if g and g.get("rings"):
            kind, coords = "poly", [_latlon(r) for r in g["rings"]]
        elif g and g.get("paths"):
            kind, coords = "line", [_latlon(p) for p in g["paths"]]
        else:
            kind, coords = "point", []
        out.append({"name": clean(a.get(name_field)), "county": clean(a.get(county_field)), "kind": kind,
                    "lat": pt[0], "lon": pt[1], "coords": coords})
    return out


def merge_shapes(shapes: list[dict]) -> list[dict]:
    """One feature per (name, county): line/polygon parts are combined, the point comes from the longest part."""
    by = {}
    for s in shapes:
        k = (s["name"].lower(), s["county"].lower())
        if k not in by:
            by[k] = dict(s, coords=list(s["coords"]))
        else:
            cur = by[k]
            if sum(map(len, s["coords"])) > sum(map(len, cur["coords"])):
                cur["lat"], cur["lon"] = s["lat"], s["lon"]
            cur["coords"] += s["coords"]
    return list(by.values())


VA_GEO_SERVICE = "https://services.dwr.virginia.gov/arcgis/rest/services/Public/StockedTroutWaters/FeatureServer"
GEOMETRY_MAX_AGE_DAYS = 7


def va_geo_url(layer: int) -> str:
    name_fields = {0: "Waterbody,COUNTY", 1: "Waterbody,County"}
    q = {"where": "1=1", "outFields": name_fields[layer], "returnGeometry": "true", "outSR": "4326",
         "maxAllowableOffset": "0.0005", "geometryPrecision": "5", "f": "json"}
    return f"{VA_GEO_SERVICE}/{layer}/query?" + urllib.parse.urlencode(q)


def parse_va_geometry(lakes: dict, reaches: dict) -> dict:
    for p in (lakes, reaches):
        if "error" in p or "features" not in p:
            raise SchemaError(f"VA geometry response changed: {str(p)[:200]}")
    shapes = arcgis_shapes(lakes, "Waterbody", "COUNTY") + arcgis_shapes(reaches, "Waterbody", "County")
    return {"source": VA_GEO_SERVICE, "label": "VA DWR stocked trout waters map", "features": merge_shapes(shapes)}


def fetch_va_geometry() -> dict:
    lakes = json.loads(http_get(va_geo_url(0)))
    time.sleep(2)
    reaches = json.loads(http_get(va_geo_url(1)))
    return parse_va_geometry(lakes, reaches)


GEOMETRY_FETCHERS = {"va": fetch_va_geometry}  # CT geometry arrives with the stocking query itself


def save_geometry(st: str, geometry: dict, data_dir: Path, now: str) -> None:
    gdir = data_dir / "geo"
    gdir.mkdir(parents=True, exist_ok=True)
    geometry = dict(geometry, fetched=now)
    (gdir / f"agency_{st}.json").write_text(json.dumps(geometry, separators=(",", ":")) + "\n")


def geometry_age_days(st: str, data_dir: Path) -> float | None:
    p = data_dir / "geo" / f"agency_{st}.json"
    if not p.exists():
        return None
    fetched = json.loads(p.read_text()).get("fetched")
    if not fetched:
        return None
    return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(fetched)).total_seconds() / 86400


FETCHERS = {"va": fetch_va, "wa": fetch_wa, "ct": fetch_ct}


# --------------------------------------------------------------------------- merge + write

def merge(old: list[dict], new: list[dict], window_start: str | None, keep_after: str) -> list[dict]:
    """Replace old entries inside the refetched window, keep older history, drop ancient rows."""
    by_id = {}
    for e in old:
        if window_start and e["date"] >= window_start:
            continue  # the new fetch is authoritative for its window (handles corrections)
        by_id[e["id"]] = e
    for e in new:
        by_id[e["id"]] = e
    merged = [e for e in by_id.values() if e["date"] >= keep_after]
    merged.sort(key=lambda e: (e["date"], e["water"]), reverse=True)
    return merged


def load_state(state: str, data_dir: Path = config.DATA_DIR) -> dict:
    p = data_dir / f"{state}.json"
    if p.exists():
        return json.loads(p.read_text())
    return {"state": state.upper(), "entries": [], "meta": {}}


def run(states: list[str], days: int, data_dir: Path = config.DATA_DIR) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    results = {}
    for i, st in enumerate(states):
        if i:
            time.sleep(1)
        doc = load_state(st, data_dir)
        meta = doc.get("meta", {})
        meta["last_attempt"] = now
        try:
            new, info = FETCHERS[st](days)
            if not new:
                raise SchemaError("source returned 0 rows")
            keep_after = (dt.date.today() - dt.timedelta(days=config.HISTORY_DAYS)).isoformat()
            doc["entries"] = merge(doc.get("entries", []), new, info.get("window_start"), keep_after)
            meta.update(status="ok", error=None, last_success=now, fetched_rows=len(new),
                        requests=info.get("requests"))
            if info.get("geometry"):
                save_geometry(st, info["geometry"], data_dir, now)
                meta.update(geometry_status="ok", geometry_updated=now)
            results[st] = f"ok ({len(new)} rows fetched, {len(doc['entries'])} kept)"
        except Exception as exc:  # keep the previous data, record the failure
            meta.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
            results[st] = "FAILED: " + meta["error"]
        if st in GEOMETRY_FETCHERS:
            age = geometry_age_days(st, data_dir)
            if age is None or age >= GEOMETRY_MAX_AGE_DAYS:  # map geometry changes rarely: weekly is enough
                try:
                    time.sleep(1)
                    save_geometry(st, GEOMETRY_FETCHERS[st](), data_dir, now)
                    meta.update(geometry_status="ok", geometry_updated=now)
                    results[st] += " + map geometry refreshed"
                except Exception as exc:
                    meta.update(geometry_status=f"failed: {type(exc).__name__}: {exc}"[:300])
                    results[st] += " (map geometry refresh FAILED, keeping cached)"
        cfg = config.STATES[st]
        doc.update(state=cfg["code"], name=cfg["name"], agency=cfg["agency"], source_page=cfg["source_page"])
        doc["meta"] = meta
        (data_dir / f"{st}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", action="append", choices=sorted(config.STATES), help="repeatable; default all")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS, help="look-back window to refetch")
    args = ap.parse_args(argv)
    results = run(args.state or list(config.STATES), args.days)
    for st, msg in results.items():
        print(f"[fetch] {st.upper()}: {msg}")
    return 0 if all(m.startswith("ok") for m in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
