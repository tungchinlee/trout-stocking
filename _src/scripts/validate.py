#!/usr/bin/env python3
"""Validate a built site: internal links, per-state entries, RSS/ICS/sitemap well-formedness, JSON-LD.

External links are checked for syntax only (no network requests, so we don't hit agency servers).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import icons  # noqa: E402
import sponsors as SP  # noqa: E402

SKIP_DIRS = {"_src", ".git", ".github"}


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.forms = 0
        self.ext_scripts: list[str] = []
        self.jsonld: list[str] = []
        self._ld = None
        self.inline_js = 0
        self.style_attrs = 0
        self.csp = None
        self._js = False
        self.sponsor_rels: list[str] = []
        self.sponsor_slots = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("a", "link") and a.get("href"):
            self.links.append(a["href"])
        if tag in ("img", "script", "iframe") and a.get("src"):
            self.links.append(a["src"])
            if tag in ("script", "iframe"):
                self.ext_scripts.append(a["src"])
        if tag == "form":
            self.forms += 1
        cls = (a.get("class") or "").split()
        if tag == "a" and "sponsor__link" in cls:
            self.sponsor_rels.append(a.get("rel") or "")
        if tag == "section" and "sponsor" in cls:
            self.sponsor_slots += 1
        if "style" in a:
            self.style_attrs += 1
        if tag == "meta" and (a.get("http-equiv") or "").lower() == "content-security-policy":
            self.csp = a.get("content")
        if tag == "script" and not a.get("src") and a.get("type") != "application/ld+json":
            self.inline_js += 1
        if tag == "script" and a.get("type") == "application/ld+json":
            self._ld = ""

    def handle_endtag(self, tag):
        if tag == "script" and self._ld is not None:
            self.jsonld.append(self._ld)
            self._ld = None

    def handle_data(self, data):
        if self._ld is not None:
            self._ld += data


def site_files(out: Path, pattern: str):
    for p in out.rglob(pattern):
        if not SKIP_DIRS.intersection(p.relative_to(out).parts):
            yield p


def target_for(link: str, page: Path, out: Path) -> Path | None:
    """Map an internal link to the file it should resolve to, or None if external."""
    parts = urlsplit(link)
    if parts.scheme in ("http", "https"):
        if not link.startswith(config.BASE_URL + "/") and link != config.BASE_URL:
            return None
        path = parts.path[len(config.BASE_PATH):] if config.BASE_PATH else parts.path
    elif parts.scheme or link.startswith("#"):
        return None
    elif link.startswith("/"):
        if config.BASE_PATH and not parts.path.startswith(config.BASE_PATH + "/"):
            return out / "__outside_base__" / parts.path.lstrip("/")
        path = parts.path[len(config.BASE_PATH):]
    else:
        rel = (page.parent / unquote(parts.path)).resolve()
        return rel / "index.html" if link.endswith("/") or rel.is_dir() else rel
    path = unquote(path)
    t = out / path.lstrip("/")
    return t / "index.html" if path.endswith("/") or path == "" else t


def _has_null(v) -> bool:
    if v is None:
        return True
    if isinstance(v, dict):
        return any(_has_null(x) for x in v.values())
    if isinstance(v, list):
        return any(_has_null(x) for x in v)
    return False


def check_html(out: Path, errors: list[str]) -> int:
    n = 0
    for page in site_files(out, "*.html"):
        if re.fullmatch(r"google[0-9a-f]+\.html", page.name):
            continue  # Search Console ownership file, not a page
        n += 1
        p = _Links()
        p.feed(page.read_text(encoding="utf-8"))
        rel = page.relative_to(out)
        if p.forms:
            errors.append(f"{rel}: contains a <form>")
        foreign = [x for x in p.ext_scripts if not x.startswith(config.BASE_PATH + "/assets/")]
        if foreign:
            errors.append(f"{rel}: loads third-party scripts/iframes {foreign[:3]}")
        if p.inline_js:
            errors.append(f"{rel}: has inline JavaScript (blocked by the CSP)")
        if p.style_attrs:
            errors.append(f"{rel}: has style= attributes (blocked by the CSP)")
        if any(r != "sponsored noopener" for r in p.sponsor_rels):
            errors.append(f"{rel}: sponsor link without rel=\"sponsored noopener\"")
        if 'id="map-app"' in page.read_text(encoding="utf-8") and p.sponsor_slots != 1:
            errors.append(f"{rel}: map panel should have exactly one Sponsored slot")
        csp = p.csp or ""
        if "script-src 'self'" not in csp or "unsafe-inline" in csp:
            errors.append(f"{rel}: missing or weak Content-Security-Policy")
        hosts = set(re.findall(r"https://[^\s;']+", csp))
        if hosts - {"https://tile.openstreetmap.org"}:
            errors.append(f"{rel}: CSP allows unexpected hosts {sorted(hosts)}")
        for raw in p.jsonld:
            try:
                ld = json.loads(raw)
            except ValueError as exc:
                errors.append(f"{rel}: bad JSON-LD ({exc})")
                continue
            if _has_null(ld):
                errors.append(f"{rel}: JSON-LD has null values")
            # Google Dataset docs: name and description required, description 50-5000 characters
            if ld.get("@type") == "Dataset":
                if not ld.get("name"):
                    errors.append(f"{rel}: Dataset without name")
                if not 50 <= len(ld.get("description", "")) <= 5000:
                    errors.append(f"{rel}: Dataset description must be 50-5000 characters")
        for link in p.links:
            if link.startswith("mailto:"):
                errors.append(f"{rel}: email link {link}")
                continue
            parts = urlsplit(link)
            if parts.scheme in ("http", "https") and not parts.netloc:
                errors.append(f"{rel}: malformed URL {link}")
            t = target_for(link, page, out)
            if t is not None and not t.exists():
                errors.append(f"{rel}: broken link {link}")
    return n


def check_rss(path: Path, errors: list[str]) -> int:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        errors.append(f"{path}: RSS not well-formed: {exc}")
        return 0
    ch = root.find("channel")
    if root.tag != "rss" or ch is None or not ch.findtext("title") or not ch.findtext("link"):
        errors.append(f"{path}: RSS missing rss/channel/title/link")
        return 0
    items = ch.findall("item")
    for it in items:
        for tag in ("title", "link", "guid", "pubDate"):
            if not it.findtext(tag):
                errors.append(f"{path}: item missing <{tag}>")
                return len(items)
        try:
            parsedate_to_datetime(it.findtext("pubDate"))
        except (TypeError, ValueError):
            errors.append(f"{path}: bad pubDate {it.findtext('pubDate')}")
    return len(items)


def check_ics(path: Path, errors: list[str]) -> int:
    raw = path.read_bytes()
    if b"\n" in raw.replace(b"\r\n", b""):
        errors.append(f"{path}: ICS lines must end with CRLF")
    phys = raw.decode("utf-8").split("\r\n")
    if phys and phys[-1] == "":
        phys.pop()
    for ln in phys:
        if len(ln.encode("utf-8")) > 75:
            errors.append(f"{path}: line longer than 75 octets")
            break
    lines: list[str] = []
    for ln in phys:  # unfold
        if ln.startswith((" ", "\t")) and lines:
            lines[-1] += ln[1:]
        else:
            lines.append(ln)
    if not lines or lines[0] != "BEGIN:VCALENDAR" or lines[-1] != "END:VCALENDAR":
        errors.append(f"{path}: must start with BEGIN:VCALENDAR and end with END:VCALENDAR")
        return 0
    if "VERSION:2.0" not in lines or not any(x.startswith("PRODID:") for x in lines):
        errors.append(f"{path}: missing VERSION/PRODID")
    events, cur, uids = 0, None, set()
    for ln in lines[1:-1]:
        if ln == "BEGIN:VEVENT":
            if cur is not None:
                errors.append(f"{path}: nested VEVENT")
                return events
            cur = {}
        elif ln == "END:VEVENT":
            if cur is None:
                errors.append(f"{path}: END:VEVENT without BEGIN")
                return events
            for req in ("UID", "DTSTAMP", "DTSTART"):
                if req not in cur:
                    errors.append(f"{path}: VEVENT missing {req}")
            if cur.get("UID") in uids:
                errors.append(f"{path}: duplicate UID {cur.get('UID')}")
            uids.add(cur.get("UID"))
            events += 1
            cur = None
        elif cur is not None:
            m = re.match(r"([A-Z-]+)[;:]", ln)
            if not m:
                errors.append(f"{path}: bad content line {ln[:60]!r}")
                continue
            cur[m.group(1)] = ln.split(":", 1)[1]
            if m.group(1) == "DTSTART" and not re.fullmatch(r"DTSTART;VALUE=DATE:\d{8}", ln):
                errors.append(f"{path}: bad DTSTART {ln}")
    if cur is not None:
        errors.append(f"{path}: unterminated VEVENT")
    return events


def check_sitemap(out: Path, errors: list[str]) -> int:
    p = out / "sitemap.xml"
    if not p.exists():
        errors.append("sitemap.xml missing")
        return 0
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    try:
        locs = [e.text for e in ET.parse(p).getroot().findall("s:url/s:loc", ns)]
    except ET.ParseError as exc:
        errors.append(f"sitemap.xml not well-formed: {exc}")
        return 0
    for loc in locs:
        t = target_for(loc, p, out)
        if t is None or not t.exists():
            errors.append(f"sitemap.xml: {loc} does not resolve to a file")
    return len(locs)


def check_pwa(out: Path, errors: list[str]) -> dict:
    """Manifest fields + icons, service worker shell list, and registration on pages."""
    info = {}
    mp = out / "manifest.webmanifest"
    try:
        m = json.loads(mp.read_text())
    except (OSError, ValueError) as exc:
        errors.append(f"manifest.webmanifest missing or invalid: {exc}")
        return info
    base = config.BASE_PATH + "/"
    for f in ("name", "short_name", "start_url", "scope", "display", "icons"):
        if not m.get(f):
            errors.append(f"manifest: missing {f}")
    if m.get("display") != "standalone":
        errors.append("manifest: display must be standalone")
    for f in ("start_url", "scope"):
        if not str(m.get(f, "")).startswith(base):
            errors.append(f"manifest: {f} {m.get(f)!r} is not under {base}")
    sizes = set()
    for ic in m.get("icons", []):
        t = target_for(ic.get("src", ""), mp, out)
        if t is None or not t.exists():
            errors.append(f"manifest: icon {ic.get('src')} missing")
            continue
        wh = icons.png_size(t.read_bytes())
        if wh is None or f"{wh[0]}x{wh[1]}" != ic.get("sizes"):
            errors.append(f"manifest: icon {ic.get('src')} is not a {ic.get('sizes')} PNG")
        else:
            sizes.add(ic["sizes"])
    for need in ("192x192", "512x512"):
        if need not in sizes:
            errors.append(f"manifest: no valid {need} icon")
    info["manifest_icons"] = sorted(sizes)

    sw = out / "sw.js"
    if not sw.exists():
        errors.append("sw.js missing")
        return info
    js = sw.read_text()
    for needle in ('addEventListener("install"', 'addEventListener("fetch"', "networkFirst("):
        if needle not in js:
            errors.append(f"sw.js: missing {needle}")
    if re.search(r'addEventListener\(\s*["\']push', js) or "pushManager" in js:
        errors.append("sw.js: push notifications are not allowed")
    mm = re.search(r"const SHELL = (\[.*?\]);", js)
    shell = json.loads(mm.group(1)) if mm else []
    if not shell:
        errors.append("sw.js: no SHELL list")
    for u in shell:
        t = target_for(u, sw, out)
        if t is None or not t.exists():
            errors.append(f"sw.js: shell URL {u} does not resolve")
    info["sw_shell"] = len(shell)

    app_js = (out / "assets" / "app.js").read_text() if (out / "assets" / "app.js").exists() else ""
    if "serviceWorker.register(BASE + '/sw.js'" not in app_js:
        errors.append("assets/app.js: service worker registration missing")
    for k in config.STATES:
        page = out / k / "index.html"
        if not page.exists():
            continue
        h = page.read_text()
        if f'src="{config.BASE_PATH}/assets/app.js"' not in h:
            errors.append(f"{k}/index.html: app.js (service worker registration) not loaded")
        if 'rel="manifest"' not in h:
            errors.append(f"{k}/index.html: no manifest link")
        if "Add to home screen" not in h:
            errors.append(f"{k}/index.html: no add-to-home-screen hint")
        if not re.search(r'href="webcal://[^"]+/' + k + r'/calendar\.ics"[^>]*>Subscribe in your calendar', h):
            errors.append(f"{k}/index.html: no 'Subscribe in your calendar' button")
    return info


def check_map(out: Path, errors: list[str]) -> dict:
    """Map data, vendored libraries + licences, tile-policy guards, map containers on pages."""
    info = {}
    for lic in ("assets/vendor/leaflet/LICENSE", "assets/vendor/markercluster/MIT-LICENCE.txt",
                "assets/vendor/leaflet/leaflet.js", "assets/vendor/markercluster/leaflet.markercluster.js"):
        if not (out / lic).exists():
            errors.append(f"{lic} missing")
    js = (out / "assets" / "app.js").read_text() if (out / "assets" / "app.js").exists() else ""
    tile_urls = set(re.findall(r"https://[a-z0-9.{}-]*tile[^'\"]*", js))
    if tile_urls != {"https://tile.openstreetmap.org/{z}/{x}/{y}.png"}:
        errors.append(f"app.js: unexpected tile URL(s) {sorted(tile_urls)}")
    if "openstreetmap.org/copyright" not in js:
        errors.append("app.js: OpenStreetMap attribution missing")
    if "getCurrentPosition" in js and not re.search(r"nearBtn\.addEventListener\('click'", js):
        errors.append("app.js: geolocation must only run from the Near me click handler")
    sw = (out / "sw.js").read_text() if (out / "sw.js").exists() else ""
    if "u.origin !== self.location.origin" not in sw:
        errors.append("sw.js: must not cache cross-origin requests (map tiles)")
    for k, cfg in config.STATES.items():
        mp = out / "map" / f"{k}.json"
        try:
            doc = json.loads(mp.read_text())
            cs = json.loads((out / "map" / f"{k}-counties.json").read_text())
        except (OSError, ValueError) as exc:
            errors.append(f"map/{k}.json or counties missing/invalid: {exc}")
            continue
        lats = [pt[0] for c in cs for poly in c["p"] for pt in poly[0]]
        lons = [pt[1] for c in cs for poly in c["p"] for pt in poly[0]]
        box = (min(lats) - .2, max(lats) + .2, min(lons) - .2, max(lons) + .2) if lats else None
        ws = doc.get("waters", [])
        if not ws:
            errors.append(f"map/{k}.json: no waters")
        located = 0
        for w in ws:
            if not (out / k / "water" / w["s"] / "index.html").exists():
                errors.append(f"map/{k}.json: water page {w['s']} missing")
            if "ll" in w:
                located += 1
                if w.get("p") not in ("agency", "agency-approx", "gnis"):
                    errors.append(f"map/{k}.json: {w['s']} has no precision label")
                if box and not (box[0] <= w["ll"][0] <= box[1] and box[2] <= w["ll"][1] <= box[3]):
                    errors.append(f"map/{k}.json: {w['s']} point {w['ll']} is outside {cfg['code']}")
        info[f"map_{k}"] = f"{located}/{len(ws)} located"
        sp = out / k / "index.html"
        if sp.exists() and 'id="map-app"' not in sp.read_text():
            errors.append(f"{k}/index.html: no map")
    home = out / "index.html"
    if home.exists() and 'id="map-app"' not in home.read_text():
        errors.append("index.html: no map")
    return info


# Search/answer crawlers named in their operators' docs (Google, OpenAI, Perplexity, Anthropic).
AI_SEARCH_BOTS = ["Googlebot", "OAI-SearchBot", "PerplexityBot", "Claude-SearchBot", "Claude-User"]


def check_robots(txt: str) -> list[str]:
    """Each search/answer bot has a group that allows / and disallows nothing (named groups replace *,
    they are not merged with it), and the Sitemap line is an absolute URL."""
    errs, groups, cur, last_ua = [], [], None, False
    for raw in txt.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, val = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not last_ua:
                cur = {"agents": [], "rules": []}
                groups.append(cur)
            cur["agents"].append(val.lower())
            last_ua = True
        else:
            last_ua = False
            if key in ("allow", "disallow") and cur is not None:
                cur["rules"].append((key, val))
    for bot in AI_SEARCH_BOTS + ["*"]:
        g = next((g for g in groups if bot.lower() in g["agents"]), None)
        if g is None:
            errs.append(f"robots.txt: no group for {bot}")
            continue
        if ("allow", "/") not in g["rules"]:
            errs.append(f"robots.txt: {bot} is not allowed /")
        if any(k == "disallow" and v for k, v in g["rules"]):
            errs.append(f"robots.txt: {bot} has a Disallow rule")
    if f"Sitemap: {config.BASE_URL}/sitemap.xml" not in txt.splitlines():
        errs.append("robots.txt: no absolute Sitemap line")
    return errs


def check_llms(txt: str, out: Path) -> list[str]:
    """llms.txt (llmstxt.org): H1 first, a "> " summary, "- [name](url)" lists, every link under BASE_URL resolves."""
    errs = []
    lines = txt.split("\n")
    if not re.match(r"# \S", lines[0] if lines else ""):
        errs.append("llms.txt: first line must be an H1")
    if not any(re.match(r"> \S", x) for x in lines):
        errs.append("llms.txt: no blockquote summary")
    links = re.findall(r"^- \[[^\]]+\]\(([^)\s]+)\)", txt, re.M)
    if len(links) < 3:
        errs.append(f"llms.txt: only {len(links)} links")
    for link in links:
        t = target_for(link, out / "llms.txt", out)
        if t is not None and not t.exists():
            errs.append(f"llms.txt: broken link {link}")
    return errs


def check_ai_files(out: Path, errors: list[str]) -> None:
    for name, fn in (("robots.txt", lambda t: check_robots(t)), ("llms.txt", lambda t: check_llms(t, out))):
        f = out / name
        if not f.exists():
            errors.append(f"{name} missing")
            continue
        errors.extend(fn(f.read_text(encoding="utf-8")))


def validate(out: Path, data_dir: Path = config.DATA_DIR) -> tuple[list[str], dict]:
    errors: list[str] = []
    stats = {"states": {}}
    for k, cfg in config.STATES.items():
        d = data_dir / f"{k}.json"
        n = len(json.loads(d.read_text()).get("entries", [])) if d.exists() else 0
        stats["states"][cfg["code"]] = n
        if n == 0:
            errors.append(f"{cfg['code']}: no entries in {d.name}")
        if not (out / k / "index.html").exists():
            errors.append(f"{cfg['code']}: state page missing")
        for f in ("feed.xml", "calendar.ics"):
            if not (out / k / f).exists():
                errors.append(f"{cfg['code']}: {f} missing")
    stats["html_pages"] = check_html(out, errors)
    errors += SP.problems(SP.load(data_dir / "sponsors.json"))
    adv = out / "advertise" / "index.html"
    if not adv.exists():
        errors.append("advertise page missing")
    elif ('class="btn" href="https://' in adv.read_text(encoding="utf-8")) != bool(config.GUMROAD_SPONSOR_URL.strip()):
        errors.append("advertise: Buy button must show only when GUMROAD_SPONSOR_URL is set")
    feeds = list(site_files(out, "feed.xml"))
    cals = list(site_files(out, "calendar.ics"))
    stats["rss_files"] = len(feeds)
    stats["rss_items"] = sum(check_rss(f, errors) for f in feeds)
    stats["ics_files"] = len(cals)
    stats["ics_events"] = sum(check_ics(f, errors) for f in cals)
    stats["sitemap_urls"] = check_sitemap(out, errors)
    check_ai_files(out, errors)
    stats.update(check_pwa(out, errors))
    stats.update(check_map(out, errors))
    return errors, stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=config.DEFAULT_OUT)
    a = ap.parse_args(argv)
    errors, stats = validate(a.out.resolve())
    print("[validate] " + json.dumps(stats))
    for e in errors[:50]:
        print("[validate] ERROR " + e)
    if len(errors) > 50:
        print(f"[validate] ... {len(errors) - 50} more errors")
    print(f"[validate] {'OK' if not errors else f'{len(errors)} errors'}")
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
