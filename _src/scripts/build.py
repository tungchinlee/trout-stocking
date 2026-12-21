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
import icons  # noqa: E402

E = html.escape
STATE_RECENT_DAYS = 120  # rows shown on the state page and in the state feeds
SRC_ITEMS = ["scripts", "tests", "data", ".github", "README.md", ".gitignore"]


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
    def __init__(self, key: str, doc: dict, now: dt.datetime):
        self.key = key
        self.cfg = config.STATES[key]
        self.code, self.name = self.cfg["code"], self.cfg["name"]
        self.meta = doc.get("meta", {})
        self.entries = sorted(doc.get("entries", []), key=lambda e: (e["date"], e["water"]), reverse=True)
        self.today = now.astimezone(ZoneInfo(self.cfg["tz"])).date()
        self.week_start = self.today - dt.timedelta(days=6)
        groups = defaultdict(list)
        for e in self.entries:
            groups[(e["water"], e["county"])].append(e)
        self.waters = []
        used = set()
        for (water, county), es in sorted(groups.items(), key=lambda kv: (kv[0][0].lower(), kv[0][1].lower())):
            base = slugify(f"{water}-{county.replace(' County', '')}")
            slug, n = base, 2
            while slug in used:
                slug, n = f"{base}-{n}", n + 1
            used.add(slug)
            self.waters.append({"water": water, "county": county, "slug": slug, "entries": es})
        self.slug_of = {(w["water"], w["county"]): w["slug"] for w in self.waters}

    @property
    def this_week(self):
        lo, hi = self.week_start.isoformat(), self.today.isoformat()
        return [e for e in self.entries if lo <= e["date"] <= hi]

    @property
    def recent(self):
        lo = (self.today - dt.timedelta(days=STATE_RECENT_DAYS)).isoformat()
        return [e for e in self.entries if e["date"] >= lo]

    def water_url(self, e: dict) -> str:
        return url(f"/{self.key}/water/{self.slug_of[(e['water'], e['county'])]}/")


# --------------------------------------------------------------------------- HTML layout

CSS = """
:root{--fg:#1b2a22;--muted:#5b6b62;--bg:#f7faf7;--card:#fff;--line:#d9e3dc;--accent:#1f6f4a;--warn:#8a5a00}
*{box-sizing:border-box}body{margin:0;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--fg);background:var(--bg)}
a{color:var(--accent)}header,main,footer{max-width:960px;margin:0 auto;padding:12px 16px}
header nav a{margin-right:12px;font-weight:600;text-decoration:none}h1{font-size:1.6rem;line-height:1.25;margin:.4em 0}
.updated{color:var(--muted);font-size:.9rem}.note{background:#fffbe6;border:1px solid #f0e2a8;padding:10px 12px;border-radius:6px;font-size:.92rem}
.fail{background:#fdecea;border-color:#f5c2bd}table{width:100%;border-collapse:collapse;background:var(--card);font-size:.93rem}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{background:#eef4f0}
td.num{text-align:right}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px}.subs a{margin-right:10px}
.muted{color:var(--muted)}footer{color:var(--muted);font-size:.85rem;border-top:1px solid var(--line);margin-top:24px}
.btn{display:inline-block;background:var(--accent);color:#fff;border:0;border-radius:6px;padding:8px 14px;font:inherit;font-weight:600;text-decoration:none;cursor:pointer}
.install{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;margin:12px 0}.hint{font-size:.9rem;margin:.6em 0 0}
ul.az{columns:2;padding-left:18px}@media(max-width:640px){ul.az{columns:1}.opt{display:none}}
"""


def page(title: str, description: str, path: str, body: str, jsonld: list | None = None,
         feeds: list[tuple[str, str]] | None = None) -> str:
    links = "".join(f'<link rel="alternate" type="application/rss+xml" title="{E(t)}" href="{E(abs_url(h))}">'
                    for t, h in (feeds or []))
    ld = "".join(f'<script type="application/ld+json">{json.dumps(j, ensure_ascii=False)}</script>'
                 for j in (jsonld or []))
    nav = " ".join(f'<a href="{url("/" + k + "/")}">{config.STATES[k]["code"]}</a>' for k in config.STATES)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(title)}</title><meta name="description" content="{E(description)}">
<link rel="canonical" href="{E(abs_url(path))}"><link rel="stylesheet" href="{url('/assets/style.css')}">
<meta property="og:title" content="{E(title)}"><meta property="og:description" content="{E(description)}">
<meta property="og:type" content="website"><meta property="og:url" content="{E(abs_url(path))}">
<link rel="manifest" href="{url('/manifest.webmanifest')}"><meta name="theme-color" content="#1f6f4a">
<link rel="icon" type="image/png" sizes="192x192" href="{url('/assets/icon-192.png')}">
<link rel="apple-touch-icon" href="{url('/assets/icon-192.png')}">
{links}{ld}</head><body>
<header><nav><a href="{url('/')}">Trout Stocking</a> {nav} <a href="{url('/about/')}">About &amp; sources</a></nav></header>
<main>
{body}
</main>
<footer>
<p>Stocking data comes from official state agencies and is republished here unchanged except for formatting.
This site is not affiliated with any agency. Always confirm with the agency before a trip.
No tracking, no cookies.</p>
<p><a href="{config.FOOTER_LINK}">Free printable coloring pages</a></p>
</footer>
<script>if("serviceWorker" in navigator){{navigator.serviceWorker.register("{url('/sw.js')}",{{scope:"{url('/')}"}});}}</script>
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
            f' <button type="button" class="btn" id="install-btn" hidden>Install app</button></p></div>'
            '<script>(function(){var d;var b=document.getElementById("install-btn");'
            'window.addEventListener("beforeinstallprompt",function(e){e.preventDefault();d=e;b.hidden=false;});'
            'b.addEventListener("click",function(){if(d){d.prompt();d=null;b.hidden=true;}});})();</script>')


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
            cells += f'<td><a href="{st.water_url(e)}">{E(e["water"])}</a></td><td>{E(e["county"])}</td>'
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
    body = (f"<h1>{E(name)} ({code}) Trout Stocking Schedule {year}</h1>{updated_line(st)}{disclaimer(st)}"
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
    write(out / k / "index.html", page(title, desc, p, body, ld, [(f"{name} trout stocking", p + "feed.xml")]))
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
    items = "".join(f'<li><a href="{url("/" + k + "/water/" + w["slug"] + "/")}">{E(w["water"])}</a> '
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
        label = f"{w['water']} ({w['county']}, {code})"
        title = f"{label} Trout Stocking History {year}"
        desc = (f"{len(es)} reported trout stockings for {w['water']} in {w['county']}, {name}. "
                f"Last stocked {fmt_date(es[0]['date'])}.")
        extra = ""
        if es[0].get("water_type") or es[0].get("town"):
            extra = f'<p class="muted">{E(" · ".join(x for x in [es[0].get("water_type"), es[0].get("town")] if x))}</p>'
        body = (f"<h1>{E(w['water'])}</h1><p>{E(w['county'])}, {E(name)} &middot; last stocked "
                f"<strong>{fmt_date(es[0]['date'])}</strong></p>{extra}{updated_line(st)}{disclaimer(st)}"
                f"{install_box(pw, w['water'])}{subs_line(pw, w['water'])}{AFFILIATE_PLACEHOLDER}<h2>Stocking history</h2>"
                f"{entries_table(st, es, show_water=False)}"
                f'<p><a href="{url(p)}">All {E(name)} stockings</a> &middot; <a href="{url(pz)}">Waters A&ndash;Z</a></p>')
        ld = [{"@context": "https://schema.org", "@type": "Dataset", "name": f"Trout stocking history: {label}",
               "description": desc, "url": abs_url(pw), "creator": gov_org(st), "isBasedOn": es[0]["source_url"],
               "spatialCoverage": {"@type": "Place", "name": f"{w['water']}, {w['county']}, {name}"},
               "dateModified": st.meta.get("last_success")},
              breadcrumbs([("Home", "/"), (name, p), (w["water"], pw)])]
        write(out / k / "water" / w["slug"] / "index.html",
              page(title, desc, pw, body, ld, [(f"{w['water']} stocking", pw + "feed.xml")]))
        write(out / k / "water" / w["slug"] / "feed.xml", rss(st, f"{label} trout stocking", pw, es[:200]))
        write(out / k / "water" / w["slug"] / "calendar.ics", ics(st, f"{label} trout stocking", es))
        paths.append(pw)
    return paths


def build_home(states: list[State], out: Path, year: int, now: dt.datetime) -> None:
    cards = []
    for st in states:
        cards.append(f'<div class="card"><h2><a href="{url("/" + st.key + "/")}">{E(st.name)} ({st.code})</a></h2>'
                     f'<p><a href="{url("/" + st.key + "/this-week/")}">{len(st.this_week)} stockings this week</a><br>'
                     f'{len(st.entries):,} reports &middot; {len(st.waters)} waters<br>'
                     f'<span class="muted">Source: {E(st.cfg["agency"])}<br>Updated {fmt_ts(st.meta.get("last_success"))}</span></p></div>')
    codes = ", ".join(st.code for st in states)
    title = f"Trout Stocking Schedules {year} by State ({codes}), updated daily"
    desc = f"Recently stocked trout waters in {', '.join(st.name for st in states)}, pulled from official state agency data every day."
    body = (f"<h1>Trout stocking schedules by state, {year}</h1>"
            f'<p>Which waters were stocked this week? Each state publishes stocking reports in its own format. '
            f'This site checks the official sources once a day and puts them in one place, with RSS and calendar feeds '
            f'for every state and every water.</p><div class="cards">{"".join(cards)}</div>'
            f'<p class="note">Schedules change with weather and water conditions. Verify with the state agency before you go. '
            f'<a href="{url("/about/")}">Sources and method</a>.</p>'
            f'<p class="updated">Site built {fmt_ts(now.isoformat())}</p>')
    ld = [{"@context": "https://schema.org", "@type": "WebSite", "name": config.SITE_NAME, "url": abs_url("/"),
           "description": desc}]
    write(out / "index.html", page(title, desc, "/", body, ld))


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
        "machine-readable or plain HTML source whose robots.txt and terms allow it, without logins or bot challenges.</p>")
    write(out / "about" / "index.html",
          page("About Trout Stocking Schedules: sources and method", "Where the stocking data comes from and how it is updated.",
               "/about/", body))


# --------------------------------------------------------------------------- feeds

def rss(st: State, title: str, path: str, entries: list[dict]) -> str:
    tz = ZoneInfo(st.cfg["tz"])
    items = []
    for e in entries:
        d = dt.datetime.combine(dt.date.fromisoformat(e["date"]), dt.time(12), tz)
        qty = f", {e['quantity']:,} fish" if e.get("quantity") else ""
        t = f"{e['water']} ({e['county']}) stocked {fmt_date(e['date'])}: {species_txt(e)}{qty}"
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
                  "SUMMARY:" + ics_escape(f"Stocked: {e['water']} ({species_txt(e)}{qty})"),
                  f"LOCATION:{ics_escape(e['water'] + ', ' + e['county'] + ', ' + st.name)}",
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


SHELL_PATHS = ["/", "/offline/", "/assets/style.css", "/manifest.webmanifest", "/assets/icon-192.png",
               "/assets/icon-512.png"]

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
  if (/\\.(ics|xml|json)$/.test(u.pathname) && !u.pathname.endsWith(".webmanifest")) return;
  if (req.mode === "navigate" || u.pathname.endsWith("/") || u.pathname.endsWith(".html")) {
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
            states.append(State(k, json.loads(p.read_text()), now))
    clear_out(out)
    year = now.year
    write(out / "assets" / "style.css", CSS.strip() + "\n")
    write(out / ".nojekyll", "")
    write(out / ".gitignore", "__pycache__/\n*.pyc\n")
    paths = ["/", "/about/"]
    build_home(states, out, year, now)
    build_about(states, out)
    for st in states:
        paths += build_state(st, out, year)
    write(out / "404.html", page("Page not found", "Page not found", "/404.html",
                                 f'<h1>Page not found</h1><p><a href="{url("/")}">Go to the home page</a></p>'))
    pwa(out, now.strftime("%Y%m%d%H%M%S"))
    write(out / "sitemap.xml", sitemap(paths, now.date().isoformat()))
    rep = health(states, now)
    write(out / "health.json", json.dumps(rep, indent=1) + "\n")
    if ship_src:
        copy_src(out)
    return {"pages": len(paths), "health": rep}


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
