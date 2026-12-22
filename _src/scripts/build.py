#!/usr/bin/env python3
"""Build the static site from data/<state>.json into dist/ (or --out).

Pages: home, about, per state (recent), per state "this week", per state waters A-Z, per water history.
Feeds: RSS + iCalendar per state and per water. Also sitemap.xml and health.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import sys
import unicodedata
from collections import defaultdict
from email.utils import format_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import geo  # noqa: E402
import icons  # noqa: E402
import sponsors as SP  # noqa: E402

E = html.escape
STATE_RECENT_DAYS = 120  # rows shown on the state page and in the state feeds
SRC_ITEMS = ["scripts", "tests", "data", "web", "vendor", ".github", "README.md", ".gitignore"]
MAP_HISTORY_DAYS = 365  # history shipped in the map JSON (sparklines)


# --------------------------------------------------------------------------- small helpers

def url(path: str) -> str:
    return config.BASE_PATH + path


def abs_url(path: str) -> str:
    return config.BASE_URL + path


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s or "water"


def fmt_date(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def fmt_ts(iso: str | None) -> str:
    if not iso:
        return "never"
    t = dt.datetime.fromisoformat(iso).astimezone(dt.timezone.utc)
    return f"{t.strftime('%b')} {t.day}, {t.year} {t.strftime('%H:%M')} UTC"


def species_txt(e: dict) -> str:
    return ", ".join(e["species"])


def qty_txt(e: dict) -> str:
    return f"{e['quantity']:,}" if e.get("quantity") else "n/a"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- model

class State:
    def __init__(self, key: str, doc: dict, now: dt.datetime, geo_dir: Path | None = None):
        self.key = key
        self.cfg = config.STATES[key]
        self.code, self.name = self.cfg["code"], self.cfg["name"]
        self.meta = doc.get("meta", {})
        self.geo_dir = str(geo_dir or geo.GEO_DIR)
        entries = [e for e in doc.get("entries", [])
                   if e.get("county", "").lower() != "statewide" and "no stockings" not in e.get("water", "").lower()]
        for e in entries:
            e["_w"] = geo.canonical_water(key, e["water"])
        self.entries = sorted(entries, key=lambda e: (e["date"], e["_w"]), reverse=True)
        self.today = now.astimezone(ZoneInfo(self.cfg["tz"])).date()
        self.week_start = self.today - dt.timedelta(days=6)
        groups = defaultdict(list)
        for e in self.entries:
            groups[(e["_w"], e["county"])].append(e)
        self.waters = []
        used = set()
        for (water, county), es in sorted(groups.items(), key=lambda kv: (kv[0][0].lower(), kv[0][1].lower())):
            base = slugify(f"{water}-{county.replace(' County', '')}")
            slug, n = base, 2
            while slug in used:
                slug, n = f"{base}-{n}", n + 1
            used.add(slug)
            loc = geo.locate(key, water, county, self.geo_dir)
            hint = es[0].get("water_type", "") or (loc or {}).get("kind", "")
            wtype = geo.water_type(water, "lake" if hint == "poly" else hint if hint not in ("line", "point") else "")
            if not wtype and loc and loc.get("kind") == "line":
                wtype = "stream"
            self.waters.append({"water": water, "display": geo.pretty_name(key, water), "county": county, "slug": slug,
                                "entries": es, "loc": loc,
                                "type": wtype, "ck": geo.county_key(county), "town": es[0].get("town", "")})
        self.slug_of = {(w["water"], w["county"]): w["slug"] for w in self.waters}
        self.display_of = {(w["water"], w["county"]): w["display"] for w in self.waters}
        self.waters.sort(key=lambda w: (w["display"].lower(), w["county"].lower()))
        self.counties = geo.counties(key, self.geo_dir)

    @property
    def this_week(self):
        lo, hi = self.week_start.isoformat(), self.today.isoformat()
        return [e for e in self.entries if lo <= e["date"] <= hi]

    @property
    def recent(self):
        lo = (self.today - dt.timedelta(days=STATE_RECENT_DAYS)).isoformat()
        return [e for e in self.entries if e["date"] >= lo]

    def display(self, e: dict) -> str:
        return self.display_of.get((e.get("_w", e["water"]), e["county"]), e["water"])

    def water_url(self, e: dict) -> str:
        return url(f"/{self.key}/water/{self.slug_of[(e.get('_w', e['water']), e['county'])]}/")


# --------------------------------------------------------------------------- HTML layout



FISH_SPRITE = ('<svg width="0" height="0" class="sr-only" aria-hidden="true" focusable="false"><symbol id="fish" viewBox="0 0 44 24">'
               '<path d="M2 12c6-8 16-10 25-7 3 1 6 3 8 5l7-6v16l-7-6c-2 2-5 4-8 5-9 3-19 1-25-7z"/>'
               '<circle cx="9" cy="10.5" r="1.8" fill="#fff"/></symbol></svg>')
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; "
       "connect-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; "
       "base-uri 'self'; form-action 'none'")


def drop_nulls(v):
    """Leave unknown values out of JSON-LD instead of emitting null (e.g. dateModified before the first fetch)."""
    if isinstance(v, dict):
        return {k: drop_nulls(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [drop_nulls(x) for x in v if x is not None]
    return v


def ld_json(j) -> str:
    # "<" escaped so a value can never close the <script> element
    return json.dumps(drop_nulls(j), ensure_ascii=False).replace("<", "\\u003c")


def page(title: str, description: str, path: str, body: str, jsonld: list | None = None,
         feeds: list[tuple[str, str]] | None = None, mapui: bool = False, full: bool = False) -> str:
    links = "".join(f'<link rel="alternate" type="application/rss+xml" title="{E(t)}" href="{E(abs_url(h))}">'
                    for t, h in (feeds or []))
    ld = "".join(f'<script type="application/ld+json">{ld_json(j)}</script>' for j in (jsonld or []))
    cur = path.strip("/").split("/")[0]
    here = ' aria-current="page"'
    nav = "".join(f'<a href="{url("/" + k + "/")}"{here if k == cur else ""}>{config.STATES[k]["code"]}</a>'
                  for k in config.STATES)
    css = ""
    js = ""
    if mapui:
        css = (f'<link rel="stylesheet" href="{url("/assets/vendor/leaflet/leaflet.css")}">'
               f'<link rel="stylesheet" href="{url("/assets/vendor/markercluster/MarkerCluster.css")}">')
        js = (f'<script defer src="{url("/assets/vendor/leaflet/leaflet.js")}"></script>'
              f'<script defer src="{url("/assets/vendor/markercluster/leaflet.markercluster.js")}"></script>')
    foot = "" if full else f"""<footer class="site-foot">
<p>Stocking data comes from official state agencies and is republished here unchanged except for formatting.
Map locations come from agency maps where published, otherwise from USGS place names (marked approximate).
Not affiliated with any agency. Always confirm with the agency before a trip. No tracking, no cookies.</p>
<p><a href="{url('/about/')}">About &amp; sources</a> &middot; <a href="{url('/advertise/')}">Advertise</a> &middot; <a href="{config.FOOTER_LINK}">Free printable coloring pages</a></p>
</footer>"""
    main_open = '<main id="main">' if full else '<main id="main" class="wrap">'
    return f"""<!doctype html>
<html lang="en" data-base="{E(config.BASE_PATH)}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<title>{E(title)}</title><meta name="description" content="{E(description)}">
<link rel="canonical" href="{E(abs_url(path))}">{css}<link rel="stylesheet" href="{url('/assets/app.css')}">
<meta property="og:title" content="{E(title)}"><meta property="og:description" content="{E(description)}">
<meta property="og:type" content="website"><meta property="og:url" content="{E(abs_url(path))}">
<link rel="manifest" href="{url('/manifest.webmanifest')}">
<meta name="theme-color" content="#1d6845" media="(prefers-color-scheme: light)"><meta name="theme-color" content="#0b1310" media="(prefers-color-scheme: dark)">
<link rel="icon" type="image/png" sizes="192x192" href="{url('/assets/icon-192.png')}">
<link rel="apple-touch-icon" href="{url('/assets/icon-192.png')}">
{links}{ld}{js}<script defer src="{url('/assets/app.js')}"></script></head><body{' class="is-full"' if full else ''}>
<a class="skip" href="#{'list' if full else 'main'}">Skip to {'the list' if full else 'content'}</a>{FISH_SPRITE}
<header class="top"><a class="brand" href="{url('/')}"><img src="{url('/assets/icon-192.png')}" alt="" width="28" height="28">Trout Stocking</a>
<nav aria-label="States">{nav}<a class="nav-about" href="{url('/about/')}">About</a></nav></header>
{main_open}
{body}
</main>
{foot}
</body></html>
"""

def disclaimer(st: State) -> str:
    cfg = st.cfg
    extra = ""
    if st.meta.get("status") == "failed":
        extra = (f'<p class="note fail"><strong>Heads up:</strong> the latest update from {E(cfg["agency"])} failed '
                 f'({fmt_ts(st.meta.get("last_attempt"))}). Showing data from the last successful fetch.</p>')
    return (f'{extra}<p class="note">Data from <a href="{E(cfg["source_page"])}">{E(cfg["agency"])}</a>. '
            f'Stockings get moved or cancelled for weather and water conditions, so verify with the agency before you go. '
            f'{E(cfg.get("notes", ""))}</p>')


def updated_line(st: State) -> str:
    return (f'<p class="updated">Last updated: <time datetime="{E(st.meta.get("last_success") or "")}">'
            f'{fmt_ts(st.meta.get("last_success"))}</time> &middot; source checked once a day</p>')


def subs_line(prefix: str, label: str) -> str:
    return (f'<p class="subs">Subscribe to {E(label)}: <a href="{url(prefix + "feed.xml")}">RSS</a>'
            f'<a href="{url(prefix + "calendar.ics")}">Calendar (.ics)</a></p>')


def install_box(prefix: str, label: str) -> str:
    """'Subscribe in your calendar' button (webcal) + visible 'Add to home screen' hint."""
    ics_https = abs_url(prefix + "calendar.ics")
    webcal = "webcal://" + ics_https.split("://", 1)[1]
    return (f'<div class="install"><a class="btn" href="{E(webcal)}">Subscribe in your calendar</a> '
            f'<span class="muted">({E(label)}; or <a href="{url(prefix + "calendar.ics")}">download the .ics file</a>)</span>'
            f'<p class="hint"><strong>Add to home screen:</strong> on iPhone/iPad tap Share, then &ldquo;Add to Home Screen&rdquo;. '
            f'On Android Chrome open the &#8942; menu, then &ldquo;Add to Home screen&rdquo; or &ldquo;Install app&rdquo;. '
            f'Pages you have opened stay readable offline.'
            f' <button type="button" class="btn btn--sm js-install" hidden>Install app</button></p></div>')

AFFILIATE_PLACEHOLDER = (
    "<!-- AFFILIATE PLACEHOLDER: no affiliate accounts exist yet. If one is added later, place a clearly "
    "labelled 'gear' block here (e.g. trout lures, waders) with rel=\"sponsored nofollow\" and a disclosure line. -->"
)


def entries_table(st: State, entries: list[dict], show_water: bool = True) -> str:
    if not entries:
        return '<p class="muted">No stockings reported in this period.</p>'
    has_qty = any(e.get("quantity") for e in entries)
    head = "<tr><th>Date</th>" + ("<th>Water</th><th>County</th>" if show_water else "") + \
           "<th>Species</th>" + ('<th class="num">Fish</th>' if has_qty else "") + '<th class="opt">Notes</th></tr>'
    rows = []
    for e in entries:
        notes = "; ".join(x for x in [e.get("category") and f"Category {e['category']}" if st.key == "va" else e.get("category"),
                                      e.get("notes"), e.get("town"), e.get("lifestage")] if x)
        cells = f'<td><time datetime="{e["date"]}">{fmt_date(e["date"])}</time></td>'
        if show_water:
            cells += f'<td><a href="{st.water_url(e)}">{E(st.display(e))}</a></td><td>{E(e["county"])}</td>'
        cells += f"<td>{E(species_txt(e))}</td>"
        if has_qty:
            cells += f'<td class="num">{qty_txt(e)}</td>'
        cells += f'<td class="opt">{E(notes)}</td>'
        rows.append(f"<tr>{cells}</tr>")
    return f"<table><thead>{head}</thead><tbody>{''.join(rows)}</tbody></table>"


def gov_org(st: State) -> dict:
    return {"@type": "GovernmentOrganization", "name": st.cfg["agency"], "url": st.cfg["agency_url"]}


def breadcrumbs(items: list[tuple[str, str]]) -> dict:
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": abs_url(p)}
                                for i, (n, p) in enumerate(items)]}


# --------------------------------------------------------------------------- map UI + map data

PREC_TEXT = {
    geo.EXACT: "Location from the {src}.",
    geo.AGENCY_APPROX: "Location from the {src}; the exact stocked section may differ.",
    geo.GNIS: "Approximate location from USGS place names (same water name and county). Confirm on the agency map before you go.",
}
ICON_NEAR = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2 4.5 20.3l.7.7L12 18l6.8 3 .7-.7z"/></svg>'
ICON_PLAY = '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>'
ICON_CLOCK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 10.4 3.6 2.1-.8 1.4L11 13V6h2z"/></svg>'
ICON_SEARCH = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 2a8 8 0 0 1 6.3 12.9l5.4 5.4-1.4 1.4-5.4-5.4A8 8 0 1 1 10 2zm0 2a6 6 0 1 0 0 12 6 6 0 0 0 0-12z"/></svg>'


def bucket(days: int) -> int:
    return 0 if days <= 3 else 1 if days <= 7 else 2 if days <= 30 else 3 if days <= 90 else 4


def ago_txt(n: int) -> str:
    if n <= 0:
        return "today"
    if n == 1:
        return "yesterday"
    if n < 14:
        return f"{n} days ago"
    if n < 60:
        return f"{round(n / 7)} weeks ago"
    return f"{round(n / 30)} months ago"


def state_bounds(states: list) -> list:
    lats, lons = [], []
    for st in states:
        for c in st.counties:
            for poly in c["polys"]:
                for lon, lat in poly[0]:
                    lats.append(lat)
                    lons.append(lon)
    if not lats:
        return [[24.5, -125.0], [49.5, -66.9]]
    return [[min(lats), min(lons)], [max(lats), max(lons)]]


def static_items(rows: list) -> str:
    """Server-rendered list (works without JS; JS replaces it with the interactive list)."""
    out = []
    for st, w, e in rows:
        n = (st.today - dt.date.fromisoformat(e["date"])).days
        b = bucket(n)
        qty = f" &middot; {e['quantity']:,} fish" if e.get("quantity") else ""
        dot = f"b{b}" if w["loc"] else "nogeo"
        out.append(f'<li><a class="item" href="{url("/" + st.key + "/water/" + w["slug"] + "/")}">'
                   f'<span class="item__dot {dot}" aria-hidden="true"></span><span><span class="item__name">{E(w["display"])}</span>'
                   f'<span class="item__meta">{E(w["county"])}, {st.code} &middot; {E(species_txt(e))}{qty}</span></span>'
                   f'<span class="item__side"><span class="badge b{b}">{ago_txt(n)}</span></span></a></li>')
    if not out:
        return '<li class="empty">No stockings reported this week. Try 30 days.</li>'
    return "".join(out)


def week_rows(states: list) -> list:
    rows = []
    for st in states:
        lo = st.week_start.isoformat()
        for w in st.waters:
            e = w["entries"][0]
            if e["date"] >= lo:
                rows.append((st, w, e))
    rows.sort(key=lambda r: (r[2]["date"], r[1]["water"]), reverse=True)
    return rows


def map_app(states: list, heading: str, full: bool, lock: str = "") -> str:
    rows = week_rows(states)
    seg_states = "" if lock else (
        '<fieldset class="fgroup"><legend>State</legend><div class="seg">' + "".join(
            f'<button type="button" class="tog" data-f="st" data-v="{st.key}" aria-pressed="true">{E(st.name)}</button>'
            for st in states) + "</div></fieldset>")
    head_tag = "h1" if full else "h2"
    return f"""<div id="map-app" class="mapapp {'mapapp--full' if full else 'mapapp--embed'}" data-states="{','.join(st.key for st in states)}" data-lock="{lock}" data-bounds="{E(json.dumps(state_bounds(states)))}">
<div class="mapapp__map" role="region" aria-label="Map of recently stocked trout waters. The list in the panel has the same information as text."></div>
<div class="map-loading" role="status">Loading waters&hellip;</div>
<div class="legend" aria-hidden="true"><span><i class="l0"></i>3 days</span><span><i class="l1"></i>7 days</span><span><i class="l2"></i>30 days</span><span><i class="l3"></i>older</span><span><i class="lx"></i>approx.</span></div>
<div class="map-tools"><button type="button" class="fab" id="tl-toggle" aria-pressed="false" aria-controls="timeline">{ICON_CLOCK}Replay 30 days</button><button type="button" class="fab" id="near" aria-pressed="false">{ICON_NEAR}Near me</button></div>
<div class="timeline" id="timeline"><button type="button" class="iconbtn" id="tl-play" aria-label="Play">{ICON_PLAY}</button><input type="range" id="tl-range" min="0" max="30" value="30" aria-label="Show stockings up to this day"><output id="tl-out" for="tl-range">Today</output></div>
<aside class="panel" data-sheet="peek" aria-label="Stocked waters: filters and list">
<button class="panel__handle" type="button" aria-label="Expand or collapse the list" aria-expanded="false"></button>
<div class="panel__head">{heading.replace('<h>', '<' + head_tag + '>').replace('</h>', '</' + head_tag + '>')}<p class="panel__summary" id="count">{len(rows)} waters stocked this week</p><p class="sr-only" aria-live="polite" id="live"></p><p class="msg" id="msg" role="status" hidden></p></div>
<div class="panel__body">
<div class="controls">
<div class="search">{ICON_SEARCH}<input id="q" type="search" placeholder="Search a water or town" aria-label="Search a water or town" autocomplete="off" enterkeyhint="search"></div>
{seg_states}
<fieldset class="fgroup"><legend>Stocked within</legend><div class="seg"><button type="button" class="tog" data-f="d" data-v="7" aria-pressed="false">7 days</button><button type="button" class="tog" data-f="d" data-v="30" aria-pressed="true">30 days</button><button type="button" class="tog" data-f="d" data-v="90" aria-pressed="false">90 days</button></div></fieldset>
<details class="more-filters"><summary>Species &amp; water type<span class="filter-dot" id="fdot" hidden></span></summary>
<fieldset class="fgroup"><legend>Species</legend><div class="seg" id="f-sp"><button type="button" class="tog" data-f="sp" data-v="" aria-pressed="true">All</button></div></fieldset>
<fieldset class="fgroup"><legend>Water type</legend><div class="seg"><button type="button" class="tog" data-f="t" data-v="all" aria-pressed="true">All</button><button type="button" class="tog" data-f="t" data-v="lake" aria-pressed="false">Lakes &amp; ponds</button><button type="button" class="tog" data-f="t" data-v="stream" aria-pressed="false">Rivers &amp; streams</button></div></fieldset>
</details>
<div class="row-opts"><label><input type="checkbox" id="onlyvis" checked> Only what&rsquo;s on the map</label></div>
</div>
<div id="detail" class="detail" hidden></div>
{sponsor_card()}
<ul class="list" id="list" aria-label="Stocked waters">{static_items(rows)}</ul>
</div>
<div class="panel__foot">Data: {", ".join(E(st.cfg["short"]) for st in states)}. Verify before you go; dashed markers are approximate.
<a href="{url('/about/')}">Sources</a> &middot; <a href="{url('/advertise/')}">Advertise</a> &middot; <a href="{config.FOOTER_LINK}">Free coloring pages</a></div>
</aside>
</div>"""


_SPONSOR: dict | None = None  # set by build() from data/sponsors.json for the build date


def sponsor_card(sp: dict | None = None) -> str:
    """Small 'Sponsored' card in the map panel: the active sponsor, or 'Your brand here'."""
    sp = sp if sp is not None else _SPONSOR
    if sp:
        return (f'<section class="sponsor" aria-label="Sponsored"><p class="sponsor__label">Sponsored</p>'
                f'<a class="sponsor__link" href="{E(sp["url"])}" rel="sponsored noopener" target="_blank">'
                f'<img src="{url("/assets/sponsors/" + sp["logo"])}" alt="{E(sp["name"])} logo" width="96" height="32" loading="lazy">'
                f'<span><strong>{E(sp["name"])}</strong> {E(sp["line"])}</span></a></section>')
    return ('<section class="sponsor sponsor--open" aria-label="Sponsored"><p class="sponsor__label">Sponsored</p>'
            '<p><strong>Your brand here.</strong> Reach anglers checking where trout were just stocked. '
            f'<a href="{url("/advertise/")}">Advertise</a></p></section>')


def _decimate(part: list, max_pts: int = 250) -> list:
    if len(part) <= max_pts:
        return part
    step = len(part) / max_pts
    return [part[int(i * step)] for i in range(max_pts)] + [part[-1]]


def minimap(st, w) -> str:
    loc = w["loc"]
    e = w["entries"][0]
    b = bucket((st.today - dt.date.fromisoformat(e["date"])).days)
    if loc:
        shape = [_decimate(p) for p in loc.get("coords") or []][:12]
        cap = PREC_TEXT[loc["precision"]].format(src=loc["source"])
        return (f'<div class="minimap" role="img" aria-label="Map of {E(w["display"])}" data-ll="{loc["lat"]},{loc["lon"]}" '
                f'data-prec="{loc["precision"]}" data-kind="{E(loc.get("kind", ""))}" data-b="{b}" data-label="{E(w["display"])}" '
                f'data-shape="{E(json.dumps(shape, separators=(",", ":")))}"></div><p class="minimap-cap">{E(cap)}</p>')
    c = next((c for c in st.counties if geo.county_key(c["lsad"] or c["name"]) == w["ck"]), None)
    center = list(geo.county_centroid(c)) if c else [(a + b2) / 2 for a, b2 in zip(*state_bounds([st]))]
    return (f'<div class="minimap" role="img" aria-label="Map of {E(w["county"])}" data-state="{st.key}" data-ck="{E(w["ck"])}" '
            f'data-center="{E(json.dumps(center))}"></div>'
            f'<p class="minimap-cap">{E(st.cfg["agency"])} doesn&rsquo;t publish a map point for this water, and we could not match it '
            f'to a USGS place name in {E(w["county"])} with confidence. The map shows the county.</p>')


SPECIES_FIX = {"Eastern Brook Trout": "Brook Trout"}  # older WA rows saved before wa_species() learned this


def map_json(st) -> dict:
    lo = (st.today - dt.timedelta(days=MAP_HISTORY_DAYS)).isoformat()
    species, sidx = [], {}
    waters = []
    for w in st.waters:
        hist = [e for e in w["entries"] if e["date"] >= lo]
        if not hist:
            continue
        h = []
        for e in hist:
            ids = []
            for sp in e["species"]:
                sp = SPECIES_FIX.get(sp, sp)
                if sp not in sidx:
                    sidx[sp] = len(species)
                    species.append(sp)
                ids.append(sidx[sp])
            h.append([e["date"], ids, e.get("quantity")])
        loc = w["loc"]
        item = {"s": w["slug"], "n": w["display"], "c": w["county"], "ck": w["ck"], "t": w["type"], "h": h}
        if w["display"] != w["water"]:
            item["on"] = w["water"]
        if w["town"]:
            item["town"] = w["town"]
        if loc:
            item["ll"] = [loc["lat"], loc["lon"]]
            item["p"] = loc["precision"]
        waters.append(item)
    exact, keyed, label = geo.agency_index(st.key, st.geo_dir)
    return {"key": st.key, "state": st.code, "name": st.name, "today": st.today.isoformat(), "agency": st.cfg["agency"],
            "geo_label": label or st.cfg["agency"], "updated": st.meta.get("last_success"), "species": species, "waters": waters}


def counties_json(st) -> list:
    out = []
    for c in st.counties:
        polys = [[[[lat, lon] for lon, lat in ring] for ring in poly] for poly in c["polys"]]
        out.append({"k": geo.county_key(c["lsad"] or c["name"]), "n": c["lsad"] or c["name"],
                    "ll": list(geo.county_centroid(c)), "p": polys})
    return out


def write_map_data(states: list, out: Path) -> dict:
    stats = {}
    for st in states:
        doc = map_json(st)
        write(out / "map" / f"{st.key}.json", json.dumps(doc, separators=(",", ":"), ensure_ascii=False))
        write(out / "map" / f"{st.key}-counties.json", json.dumps(counties_json(st), separators=(",", ":")))
        located = [w for w in doc["waters"] if "ll" in w]
        prec = defaultdict(int)
        for w in located:
            prec[w["p"]] += 1
        stats[st.code] = {"waters": len(doc["waters"]), "located": len(located), "by_precision": dict(prec)}
    return stats


def copy_assets(out: Path) -> None:
    web = config.ROOT / "web"
    for f in ("app.css", "app.js"):
        shutil.copy2(web / f, out / "assets" / f)
    shutil.copy2(web / "googlee57772db431dfd71.html", out / "googlee57772db431dfd71.html")  # Search Console ownership file
    vend = config.ROOT / "vendor"
    if vend.exists():
        shutil.copytree(vend, out / "assets" / "vendor", dirs_exist_ok=True)
    logos = web / "sponsors"
    if logos.exists():
        shutil.copytree(logos, out / "assets" / "sponsors", dirs_exist_ok=True, ignore=shutil.ignore_patterns(".*"))


# --------------------------------------------------------------------------- pages

def build_state(st: State, out: Path, year: int) -> list[str]:
    paths = []
    k, code, name = st.key, st.code, st.name
    week = st.this_week
    # state page
    p = f"/{k}/"
    title = f"{code} Trout Stocking Schedule {year}, updated daily"
    desc = (f"Which {name} waters were stocked with trout recently: {len(week)} stockings in the last 7 days. "
            f"Data from {st.cfg['agency']}, checked daily.")
    answer = ""
    if st.entries:
        e0 = st.entries[0]
        answer = (f'<p class="answer">{len(week)} trout stocking{"" if len(week) == 1 else "s"} reported in {E(name)} '
                  f'in the last 7 days. Most recent: <a href="{st.water_url(e0)}">{E(st.display(e0))}</a> '
                  f'({E(e0["county"])}) on {fmt_date(e0["date"])}.</p>')
    body = (f"<h1>{E(name)} ({code}) Trout Stocking Schedule {year}</h1>{answer}{updated_line(st)}{disclaimer(st)}"
            + map_app([st], f"<h>{E(name)} on the map</h>", full=False, lock=k) +
            f'<p><strong><a href="{url(p + "this-week/")}">{len(week)} stockings this week</a></strong> '
            f'({fmt_date(st.week_start.isoformat())} &ndash; {fmt_date(st.today.isoformat())}) &middot; '
            f'<a href="{url(p + "waters/")}">All {len(st.waters)} stocked waters A&ndash;Z</a></p>'
            f'{install_box(p, f"all {name} stockings")}{subs_line(p, f"{name} stockings")}{AFFILIATE_PLACEHOLDER}'
            f"<h2>Most recent stockings (last {STATE_RECENT_DAYS} days)</h2>{entries_table(st, st.recent)}")
    ld = [{"@context": "https://schema.org", "@type": "Dataset", "name": f"{name} trout stocking reports",
           "description": desc, "url": abs_url(p), "creator": gov_org(st), "isBasedOn": st.cfg["source_page"],
           "spatialCoverage": {"@type": "Place", "name": f"{name}, USA"},
           "dateModified": st.meta.get("last_success"),
           "temporalCoverage": f"{st.entries[-1]['date']}/{st.entries[0]['date']}" if st.entries else None,
           "distribution": [{"@type": "DataDownload", "encodingFormat": "application/rss+xml", "contentUrl": abs_url(p + "feed.xml")},
                            {"@type": "DataDownload", "encodingFormat": "text/calendar", "contentUrl": abs_url(p + "calendar.ics")}]},
          breadcrumbs([("Home", "/"), (f"{name} trout stocking", p)])]
    write(out / k / "index.html", page(title, desc, p, body, ld, [(f"{name} trout stocking", p + "feed.xml")], mapui=True))
    paths.append(p)

    # this week
    pw = f"/{k}/this-week/"
    title = f"Trout Stocked This Week in {name} ({code}), {fmt_date(st.today.isoformat())}"
    desc = f"{len(week)} {name} trout stockings from {fmt_date(st.week_start.isoformat())} to {fmt_date(st.today.isoformat())}."
    body = (f"<h1>{E(name)} trout stocked this week</h1>"
            f'<p>{fmt_date(st.week_start.isoformat())} &ndash; {fmt_date(st.today.isoformat())} ({E(st.cfg["tz"])})</p>'
            f"{updated_line(st)}{disclaimer(st)}{install_box(p, f'all {name} stockings')}{entries_table(st, week)}"
            f'<p><a href="{url(p)}">Full {E(name)} schedule</a></p>')
    write(out / k / "this-week" / "index.html",
          page(title, desc, pw, body, [breadcrumbs([("Home", "/"), (name, p), ("This week", pw)])],
               [(f"{name} trout stocking", p + "feed.xml")]))
    paths.append(pw)

    # waters A-Z
    pz = f"/{k}/waters/"
    items = "".join(f'<li><a href="{url("/" + k + "/water/" + w["slug"] + "/")}">{E(w["display"])}</a> '
                    f'<span class="muted">({E(w["county"])}, last {fmt_date(w["entries"][0]["date"])})</span></li>'
                    for w in st.waters)
    body = f"<h1>{E(name)} stocked trout waters A&ndash;Z</h1>{updated_line(st)}{disclaimer(st)}<ul class=\"az\">{items}</ul>"
    write(out / k / "waters" / "index.html",
          page(f"{name} Stocked Trout Waters A-Z ({len(st.waters)} waters)",
               f"Every {name} water with a reported trout stocking, with the last stocking date.", pz, body,
               [breadcrumbs([("Home", "/"), (name, p), ("Waters A-Z", pz)])]))
    paths.append(pz)

    # feeds for the state
    write(out / k / "feed.xml", rss(st, f"{name} trout stocking", p, st.recent[:200]))
    write(out / k / "calendar.ics", ics(st, f"{code} trout stocking", st.recent))

    # per water
    for w in st.waters:
        pw = f"/{k}/water/{w['slug']}/"
        es = w["entries"]
        dn = w["display"]
        label = f"{dn} ({w['county']}, {code})"
        title = f"{label} Trout Stocking History {year}"
        desc = (f"{len(es)} reported trout stocking{'' if len(es) == 1 else 's'} for {dn} in {w['county']}, {name}. "
                f"Last stocked {fmt_date(es[0]['date'])}.")
        extra = ""
        if es[0].get("water_type") or es[0].get("town"):
            extra = f'<p class="muted">{E(" · ".join(x for x in [es[0].get("water_type"), es[0].get("town")] if x))}</p>'
        listed = (f'<p class="muted">Listed by {E(st.cfg["short"])} as &ldquo;{E(w["water"])}&rdquo;</p>'
                  if dn != w["water"] else "")
        body = (f"<h1>{E(dn)}</h1>{listed}<p>{E(w['county'])}, {E(name)} &middot; last stocked "
                f"<strong>{fmt_date(es[0]['date'])}</strong></p>{extra}{minimap(st, w)}{updated_line(st)}{disclaimer(st)}"
                f"{install_box(pw, dn)}{subs_line(pw, dn)}{AFFILIATE_PLACEHOLDER}<h2>Stocking history</h2>"
                f"{entries_table(st, es, show_water=False)}"
                f'<p><a href="{url(p)}">All {E(name)} stockings</a> &middot; <a href="{url(pz)}">Waters A&ndash;Z</a></p>')
        ld = [{"@context": "https://schema.org", "@type": "Dataset", "name": f"Trout stocking history: {label}",
               "description": desc, "url": abs_url(pw), "creator": gov_org(st), "isBasedOn": es[0]["source_url"],
               "spatialCoverage": {"@type": "Place", "name": f"{dn}, {w['county']}, {name}"},
               "dateModified": st.meta.get("last_success")},
              breadcrumbs([("Home", "/"), (name, p), (dn, pw)])]
        write(out / k / "water" / w["slug"] / "index.html",
              page(title, desc, pw, body, ld, [(f"{dn} stocking", pw + "feed.xml")], mapui=True))
        write(out / k / "water" / w["slug"] / "feed.xml", rss(st, f"{label} trout stocking", pw, es[:200]))
        write(out / k / "water" / w["slug"] / "calendar.ics", ics(st, f"{label} trout stocking", es))
        paths.append(pw)
    return paths


def build_home(states: list[State], out: Path, year: int, now: dt.datetime) -> None:
    codes = ", ".join(st.code for st in states)
    names = ", ".join(st.name for st in states)
    title = f"Trout Stocking Schedules {year} by State ({codes}), updated daily"
    desc = f"Map of recently stocked trout waters in {names}, from official state agency data checked every day."
    newest = max((st.meta.get("last_success") or "" for st in states), default="")
    heading = (f'<h>Where trout were just stocked</h><p class="panel__summary panel__intro">Official reports from {E(names)}, '
               f'checked daily &middot; updated <time datetime="{E(newest)}">{fmt_date(newest[:10]) if newest else "never"}</time></p>')
    body = map_app(states, heading, full=True)
    ld = [{"@context": "https://schema.org", "@type": "WebSite", "name": config.SITE_NAME, "url": abs_url("/"),
           "description": desc},
          {"@context": "https://schema.org", "@type": "Dataset", "name": f"US trout stocking reports ({codes})",
           "description": desc, "url": abs_url("/"), "dateModified": newest or None,
           "creator": [gov_org(st) for st in states], "spatialCoverage": [{"@type": "Place", "name": f"{st.name}, USA"} for st in states]}]
    write(out / "index.html", page(title, desc, "/", body, ld, mapui=True, full=True))

def build_about(states: list[State], out: Path) -> None:
    rows = "".join(
        f"<tr><td>{st.code}</td><td><a href=\"{E(st.cfg['source_page'])}\">{E(st.cfg['agency'])}</a></td>"
        f"<td>{E(st.cfg['format'])}</td><td>{E(st.cfg['update_frequency'])}</td></tr>" for st in states)
    body = (
        "<h1>About this site, sources and method</h1>"
        "<p>Each day a script requests each state's official stocking data once (Connecticut: once per map layer, two layers), "
        "normalizes it to water, county, species, date and fish count where published, and rebuilds these static pages. "
        "Nothing is changed except formatting. If a source fails or changes format, the last good data stays up "
        "and the page shows a warning.</p>"
        f"<table><thead><tr><th>State</th><th>Source</th><th>Format</th><th>Update frequency</th></tr></thead><tbody>{rows}</tbody></table>"
        "<h2>Limits</h2><ul><li>Agencies post stockings after the fact. Most states don't publish future dates.</li>"
        "<li>Connecticut's map only gives the latest stocking date per site. History here starts when this site began collecting.</li>"
        "<li>Virginia's schedule does not list fish counts.</li></ul>"
        "<h2>Why some states are missing</h2><p>States are added only when the data can be fetched politely from a public, "
        "machine-readable or plain HTML source whose robots.txt and terms allow it, without logins or bot challenges.</p>"
        "<h2>Map locations</h2><ul>"
        "<li><strong>Agency map</strong> (solid markers): Virginia DWR's stocked trout waters map (ArcGIS, refreshed weekly) and "
        "Connecticut DEEP's trout stocking map (ArcGIS, with each daily fetch). A marker sits on the stocked reach or lake.</li>"
        "<li><strong>USGS place names</strong> (dashed markers, &ldquo;approximate&rdquo;): for waters without an agency point, we look up the "
        "<a href=\"https://www.usgs.gov/us-board-on-geographic-names/download-gnis-data\">USGS GNIS Domestic Names</a> file and accept a "
        "match only when the water name and the county both agree and the name is unique in that county. Only lakes and reservoirs are matched: "
        "a GNIS stream point marks the stream's mouth, which we measured up to about 35 km from Virginia's stocked reaches. "
        "GNIS is public domain; thank you to the U.S. Geological Survey.</li>"
        "<li><strong>County only</strong>: everything else is shown by shading its county (US Census Bureau cartographic boundary files, 2021) "
        "and in the lists.</li>"
        "<li>Base map &copy; <a href=\"https://www.openstreetmap.org/copyright\">OpenStreetMap</a> contributors, using the OpenStreetMap "
        "Foundation's tile server under its usage policy (no bulk or offline downloads). Map library: Leaflet (BSD-2-Clause) and "
        "Leaflet.markercluster (MIT), served from this site.</li></ul>"
        "<h2>Privacy</h2><p>No cookies, analytics, accounts or forms. &ldquo;Near me&rdquo; asks your browser for your location only when you "
        "press it; distances are worked out on your device and nothing is sent to us. Map tiles are loaded from OpenStreetMap's servers, "
        "which see your IP address like any website you visit.</p>")
    write(out / "about" / "index.html",
          page("About Trout Stocking Schedules: sources and method", "Where the stocking data comes from and how it is updated.",
               "/about/", body))


def build_advertise(states: list[State], out: Path) -> None:
    """/advertise/: audience, honest traffic status, what a sponsor gets, specs, price, Gumroad button."""
    names = ", ".join(st.name for st in states)
    waters = sum(len(st.waters) for st in states)
    price, days = config.SPONSOR_PRICE, config.SPONSOR_DAYS
    buy_url = (config.GUMROAD_SPONSOR_URL or "").strip()
    buy = (f'<p><a class="btn" href="{E(buy_url)}" rel="noopener">Buy {days} days on Gumroad ({E(price)})</a></p>'
           '<p class="muted">Checkout is handled by Gumroad. It asks for your brand name, link, one line of text and a logo URL.</p>'
           ) if buy_url else '<p class="muted">The checkout link is coming soon.</p>'
    now = (f"Current sponsor: {E(_SPONSOR['name'])} (until {E(_SPONSOR['end'])})." if _SPONSOR
           else "The slot is open right now.")
    body = (
        "<h1>Advertise on Trout Stocking Schedules</h1>"
        f"<p class=\"lede\">One sponsor at a time, for {days} days, in the panel next to the stocking map. {now}</p>"
        "<h2>Who reads this site</h2>"
        f"<p>Trout anglers in {E(names)} checking which waters were just stocked, usually right before a trip. "
        f"The site tracks {waters:,} stocked waters from official state agency data, updated every day, with a map, "
        "per-water history pages and calendar feeds. A good fit for fly shops, lure and tackle makers, guides, outfitters "
        "and fishing apps.</p>"
        "<h2>Traffic</h2>"
        "<p><strong>New site, traffic numbers coming soon.</strong> We run no analytics or tracking today, so there are no "
        "visitor numbers to publish yet, and we won't make any up. Once privacy-friendly stats are in place, monthly page views "
        "will be posted here. Until then the price is set low.</p>"
        "<h2>What you get</h2><ul>"
        "<li>A &ldquo;Sponsored&rdquo; card in the map panel on the home page and on every state map.</li>"
        f"<li>Exclusive: no other sponsor or ad network for those {days} days.</li>"
        "<li>A direct link to your site, marked <code>rel=\"sponsored\"</code> as Google asks for paid links. Your logo is served "
        "from this site, so readers aren't tracked.</li></ul>"
        "<h2>Slot specs</h2><table><tbody>"
        "<tr><th scope=\"row\">Logo</th><td>PNG, JPG or SVG, 192&times;64 px (shown at 96&times;32), transparent background preferred</td></tr>"
        "<tr><th scope=\"row\">Name</th><td>Up to 30 characters</td></tr>"
        f"<tr><th scope=\"row\">Line</th><td>Up to {SP.LINE_MAX} characters</td></tr>"
        "<tr><th scope=\"row\">Link</th><td>One https URL (your own UTM tags are fine)</td></tr>"
        f"<tr><th scope=\"row\">Run</th><td>{days} days, live within 2 business days of payment, removed automatically at the end</td></tr>"
        "</tbody></table>"
        f"<h2>Price</h2><p class=\"price\"><strong>{E(price)}</strong> for {days} days (launch price)</p>{buy}"
        "<h2>What we don&rsquo;t accept</h2><p>Gambling, adult content, get-rich offers, crypto tokens, counterfeit gear, "
        "and anything unrelated to fishing or the outdoors. Orders we can&rsquo;t run are refunded in full, and so is any order "
        "that isn&rsquo;t live within 2 business days.</p>")
    write(out / "advertise" / "index.html",
          page("Advertise on Trout Stocking Schedules", f"Sponsor the trout stocking map: one exclusive slot for {days} days, {price}. "
               "Audience: anglers checking recent stockings.", "/advertise/", body))


# --------------------------------------------------------------------------- feeds

def rss(st: State, title: str, path: str, entries: list[dict]) -> str:
    tz = ZoneInfo(st.cfg["tz"])
    items = []
    for e in entries:
        d = dt.datetime.combine(dt.date.fromisoformat(e["date"]), dt.time(12), tz)
        qty = f", {e['quantity']:,} fish" if e.get("quantity") else ""
        t = f"{st.display(e)} ({e['county']}) stocked {fmt_date(e['date'])}: {species_txt(e)}{qty}"
        link = abs_url(st.water_url(e)[len(config.BASE_PATH):])
        items.append(
            f"<item><title>{E(t)}</title><link>{E(link)}</link>"
            f'<guid isPermaLink="false">{e["state"]}-{e["id"]}</guid><pubDate>{format_datetime(d)}</pubDate>'
            f"<description>{E(t + '. Source: ' + st.cfg['agency'] + '. Verify before you go.')}</description></item>")
    last = st.meta.get("last_success")
    lb = format_datetime(dt.datetime.fromisoformat(last)) if last else format_datetime(dt.datetime.now(dt.timezone.utc))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>'
            f"<title>{E(title)}</title><link>{E(abs_url(path))}</link>"
            f'<atom:link href="{E(abs_url(path + "feed.xml"))}" rel="self" type="application/rss+xml"/>'
            f"<description>{E(title)}. Data from {E(st.cfg['agency'])}.</description><language>en-us</language>"
            f"<lastBuildDate>{lb}</lastBuildDate>{''.join(items)}</channel></rss>\n")


def ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_fold(line: str) -> str:
    """Fold to 75 octets per RFC 5545 section 3.1."""
    b = line.encode("utf-8")
    if len(b) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        c = ch.encode("utf-8")
        limit = 75 if not parts else 74
        if len(cur) + len(c) > limit:
            parts.append(cur.decode("utf-8"))
            cur = b""
        cur += c
    parts.append(cur.decode("utf-8"))
    return "\r\n ".join(parts)


def ics(st: State, name: str, entries: list[dict]) -> str:
    stamp = (st.meta.get("last_success") or dt.datetime.now(dt.timezone.utc).isoformat())
    stamp = dt.datetime.fromisoformat(stamp).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//trout-stocking//static site//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{ics_escape(name)}", "X-PUBLISHED-TTL:PT12H",
             "REFRESH-INTERVAL;VALUE=DURATION:PT12H"]
    for e in entries:
        d = dt.date.fromisoformat(e["date"])
        qty = f", {e['quantity']:,} fish" if e.get("quantity") else ""
        link = abs_url(st.water_url(e)[len(config.BASE_PATH):])
        lines += ["BEGIN:VEVENT", f"UID:{e['state']}-{e['id']}@trout-stocking", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}",
                  f"DTEND;VALUE=DATE:{(d + dt.timedelta(days=1)).strftime('%Y%m%d')}",
                  "SUMMARY:" + ics_escape(f"Stocked: {st.display(e)} ({species_txt(e)}{qty})"),
                  f"LOCATION:{ics_escape(st.display(e) + ', ' + e['county'] + ', ' + st.name)}",
                  f"DESCRIPTION:{ics_escape('Reported by ' + st.cfg['agency'] + '. Verify before you go. ' + link)}",
                  f"URL:{link}", "TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(ics_fold(x) for x in lines) + "\r\n"


# --------------------------------------------------------------------------- health + sitemap + sync

def health(states: list[State], now: dt.datetime) -> dict:
    report = {"generated": now.isoformat(), "states": {}}
    for st in states:
        m = st.meta
        problems = []
        if m.get("status") != "ok":
            problems.append(f"FETCH FAILED: {m.get('error')}")
        if m.get("last_success"):
            age_h = (now - dt.datetime.fromisoformat(m["last_success"])).total_seconds() / 3600
            if age_h > config.STALE_FETCH_HOURS:
                problems.append(f"STALE: last successful fetch {age_h:.0f}h ago")
        else:
            problems.append("STALE: never fetched successfully")
        newest = st.entries[0]["date"] if st.entries else None
        warn = []
        if newest:
            quiet = (st.today - dt.date.fromisoformat(newest)).days
            if quiet > config.QUIET_DAYS:
                warn.append(f"QUIET: newest stocking is {quiet} days old (off-season, or source stopped updating)")
        report["states"][st.code] = {"status": "fail" if problems else ("warn" if warn else "ok"),
                                     "problems": problems, "warnings": warn, "entries": len(st.entries),
                                     "waters": len(st.waters), "this_week": len(st.this_week),
                                     "newest_stocking": newest, "last_success": m.get("last_success"),
                                     "last_attempt": m.get("last_attempt")}
    return report


def sitemap(paths: list[str], lastmod: str) -> str:
    items = "".join(f"<url><loc>{E(abs_url(p))}</loc><lastmod>{lastmod}</lastmod></url>" for p in paths)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>\n')


# Search/answer crawlers named in their operators' docs: Google Search, OpenAI (ChatGPT search), Perplexity, Anthropic.
# Crawlers only read robots.txt at the host root, so on a github.io project site this file states intent;
# the file that takes effect is https://tungchinlee.github.io/robots.txt.
AI_SEARCH_BOTS = ["Googlebot", "OAI-SearchBot", "PerplexityBot", "Claude-SearchBot", "Claude-User"]


def robots_txt() -> str:
    return ("# Search and answer-engine crawlers are welcome.\n"
            "# Note: crawlers only read robots.txt at the host root (https://tungchinlee.github.io/robots.txt).\n"
            + "".join(f"User-agent: {b}\n" for b in AI_SEARCH_BOTS) + "Allow: /\n\n"
            "User-agent: *\nAllow: /\n\n"
            f"Sitemap: {abs_url('/sitemap.xml')}\n")


def llms_txt(states: list) -> str:
    """llms.txt per llmstxt.org: H1, blockquote summary, details, then H2 sections of [name](url): notes links."""
    names = ", ".join(st.name for st in states)
    lines = [f"# {config.SITE_NAME}", "",
             f"> Recent trout stockings in {names} (USA), republished from each state's official wildlife agency data "
             "and checked once a day. One page per state, a this-week page, and a page per water with its stocking history.", "",
             "Not affiliated with any agency. Agencies post stockings after the fact and sometimes move or cancel them, "
             "so verify with the agency before a trip. Each state and each water has RSS and iCalendar feeds.", ""]
    for st in states:
        k, n = st.key, st.name
        lines += [f"## {n} ({st.code})", "",
                  f"- [{n} trout stocking schedule]({abs_url('/' + k + '/')}): map and stockings from the last {STATE_RECENT_DAYS} days",
                  f"- [{n} trout stocked this week]({abs_url('/' + k + '/this-week/')}): stockings from the last 7 days",
                  f"- [{n} stocked waters A-Z]({abs_url('/' + k + '/waters/')}): {len(st.waters)} waters, each with its own history page",
                  f"- [Source: {st.cfg['agency']}]({st.cfg['source_page']}): the official data this site republishes", ""]
    lines += ["## About", "", f"- [About, sources and method]({abs_url('/about/')}): where the data comes from, update schedule, map locations, limits", ""]
    return "\n".join(lines)


def copy_src(out: Path) -> None:
    """Ship the source inside the deploy repo so the GitHub Action can rebuild it."""
    src = out / "_src"
    if src.resolve() == config.ROOT.resolve():
        pass  # running inside the deploy repo already
    else:
        for item in SRC_ITEMS:
            s = config.ROOT / item
            if not s.exists():
                continue
            d = src / item
            if s.is_dir():
                shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(s, d)
    wf = config.ROOT / ".github" / "workflows"
    if wf.exists():
        shutil.copytree(wf, out / ".github" / "workflows", dirs_exist_ok=True)


def clear_out(out: Path) -> None:
    keep = {".git"}
    if (out / "_src").resolve() == config.ROOT.resolve():
        keep.add("_src")
    out.mkdir(parents=True, exist_ok=True)
    for child in out.iterdir():
        if child.name in keep:
            continue
        shutil.rmtree(child) if child.is_dir() else child.unlink()


RUNTIME_PAGES = 30  # last-viewed pages kept for offline use


def pwa(out: Path, build_id: str) -> None:
    for n in (192, 512):
        (out / "assets").mkdir(parents=True, exist_ok=True)
        (out / "assets" / f"icon-{n}.png").write_bytes(icons.png_bytes(n))
    manifest = {
        "name": "Trout Stocking Schedules",
        "short_name": "Trout Stocking",
        "description": "Recently stocked trout waters from official state data, updated daily.",
        "start_url": url("/"),
        "scope": url("/"),
        "display": "standalone",
        "background_color": "#f7faf7",
        "theme_color": "#1f6f4a",
        "icons": [{"src": url(f"/assets/icon-{n}.png"), "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"}
                  for n in (192, 512)],
    }
    write(out / "manifest.webmanifest", json.dumps(manifest, indent=1) + "\n")
    shell = [url(p) for p in SHELL_PATHS]
    write(out / "sw.js", SW_TEMPLATE.replace("__BUILD__", build_id).replace("__SHELL__", json.dumps(shell))
          .replace("__OFFLINE__", url("/offline/")).replace("__MAX__", str(RUNTIME_PAGES)))
    write(out / "offline" / "index.html",
          page("Offline", "You are offline.", "/offline/",
               "<h1>You are offline</h1><p>This page hasn't been saved on this device yet. "
               "Pages you opened before are available offline. Connect to the internet to get the latest stockings.</p>"))


SHELL_PATHS = ["/", "/offline/", "/assets/app.css", "/assets/app.js", "/manifest.webmanifest", "/assets/icon-192.png",
               "/assets/icon-512.png", "/assets/vendor/leaflet/leaflet.js", "/assets/vendor/leaflet/leaflet.css",
               "/assets/vendor/markercluster/leaflet.markercluster.js", "/assets/vendor/markercluster/MarkerCluster.css"]

# Service worker: precache the app shell; network-first for pages (keeps the last-viewed ones for offline);
# cache-first for static assets; feeds (.ics/.xml) and health.json always go to the network. No push.
SW_TEMPLATE = """// trout-stocking service worker, build __BUILD__
const SHELL_CACHE = "shell-__BUILD__";
const PAGE_CACHE = "pages-v1";
const SHELL = __SHELL__;
const OFFLINE = "__OFFLINE__";
const MAX_PAGES = __MAX__;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((k) => k.startsWith("shell-") && k !== SHELL_CACHE).map((k) => caches.delete(k))
  )).then(() => self.clients.claim()));
});

async function trim(cache) {
  const keys = await cache.keys();
  for (let i = 0; i < keys.length - MAX_PAGES; i++) await cache.delete(keys[i]);
}

async function networkFirst(request) {
  const cache = await caches.open(PAGE_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) {
      await cache.delete(request);          // re-insert so the key order tracks "last viewed"
      await cache.put(request, response.clone());
      trim(cache);
    }
    return response;
  } catch (err) {
    return (await cache.match(request)) || (await caches.match(request)) || (await caches.match(OFFLINE));
  }
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const u = new URL(req.url);
  if (req.method !== "GET" || u.origin !== self.location.origin) return;
  // Map tiles are cross-origin and never cached here (tile.openstreetmap.org does not allow offline use).
  if (/\\.(ics|xml)$/.test(u.pathname) || u.pathname.endsWith("/health.json")) return;
  if (req.mode === "navigate" || u.pathname.endsWith("/") || u.pathname.endsWith(".html") || u.pathname.includes("/map/")) {
    event.respondWith(networkFirst(req));
    return;
  }
  event.respondWith(caches.match(req).then((hit) => hit || fetch(req)));
});
"""


def build(out: Path = config.DEFAULT_OUT, data_dir: Path = config.DATA_DIR, now: dt.datetime | None = None,
          ship_src: bool = True) -> dict:
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0)
    states = []
    for k in config.STATES:
        p = data_dir / f"{k}.json"
        if p.exists():
            states.append(State(k, json.loads(p.read_text()), now, data_dir / "geo"))
    global _SPONSOR
    _SPONSOR = SP.active(SP.load(data_dir / "sponsors.json"), now.date())
    clear_out(out)
    year = now.year
    (out / "assets").mkdir(parents=True, exist_ok=True)
    copy_assets(out)
    write(out / ".nojekyll", "")
    write(out / ".gitignore", "__pycache__/\n*.pyc\n")
    paths = ["/", "/about/", "/advertise/"]
    build_home(states, out, year, now)
    build_about(states, out)
    build_advertise(states, out)
    for st in states:
        paths += build_state(st, out, year)
    write(out / "404.html", page("Page not found", "Page not found", "/404.html",
                                 f'<h1>Page not found</h1><p><a href="{url("/")}">Go to the home page</a></p>'))
    map_stats = write_map_data(states, out)
    pwa(out, now.strftime("%Y%m%d%H%M%S"))
    write(out / "sitemap.xml", sitemap(paths, now.date().isoformat()))
    write(out / "robots.txt", robots_txt())
    write(out / "llms.txt", llms_txt(states))
    rep = health(states, now)
    write(out / "health.json", json.dumps(rep, indent=1) + "\n")
    if ship_src:
        copy_src(out)
    return {"pages": len(paths), "health": rep, "map": map_stats}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=config.DEFAULT_OUT)
    ap.add_argument("--no-src", action="store_true", help="don't copy source into <out>/_src")
    a = ap.parse_args(argv)
    res = build(a.out.resolve(), ship_src=not a.no_src)
    print(f"[build] {res['pages']} HTML pages in sitemap -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
