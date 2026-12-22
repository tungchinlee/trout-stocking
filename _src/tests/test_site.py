"""Parser tests on saved fixtures + build/validate tests on a temp site. Run: python -m unittest -v"""
import datetime as dt
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import build  # noqa: E402
import daily  # noqa: E402
import sponsors as SP  # noqa: E402
import fetch  # noqa: E402
import geo  # noqa: E402
import icons  # noqa: E402
import validate  # noqa: E402

FX = HERE / "fixtures"
NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc)


def fixture_entries():
    return {
        "va": fetch.parse_va((FX / "va_default.html").read_text()),
        "wa": fetch.parse_wa(json.loads((FX / "wa.json").read_text())),
        "ct": fetch.parse_ct(json.loads((FX / "ct_streams.json").read_text()))
              + fetch.parse_ct(json.loads((FX / "ct_lakes.json").read_text())),
    }


class ParserTests(unittest.TestCase):
    def test_va(self):
        es = fetch.parse_va((FX / "va_default.html").read_text())
        self.assertEqual(len(es), 7)
        first = es[0]
        self.assertEqual(first["date"], "2026-12-18")
        self.assertEqual(first["county"], "Augusta County")
        self.assertEqual(first["water"], "North River (Gorge)")
        self.assertEqual(first["species"], ["Rainbow Trout", "Brown Trout", "Brook Trout"])
        self.assertIsNone(first["quantity"])
        self.assertIn("National Forest Water", first["notes"])
        pedlar = [e for e in es if e["water"].startswith("Pedlar")][0]
        self.assertEqual(pedlar["water"], "Pedlar River (Upper)")  # [Heritage Day Water] moved to notes
        self.assertIn("Heritage Day Water", pedlar["notes"])
        for e in es:
            self.assertTrue(e["source_url"].startswith("https://dwr.virginia.gov/"))

    def test_va_schema_change_is_detected(self):
        page = (FX / "va_default.html").read_text().replace(">Waterbody<", ">Water<")
        with self.assertRaises(fetch.SchemaError):
            fetch.parse_va(page)

    def test_wa(self):
        rows = json.loads((FX / "wa.json").read_text())
        es = fetch.parse_wa(rows)
        self.assertEqual(len(es), len(rows))
        self.assertEqual(es[0]["water"], "GIBBS LK (JEFF)")
        self.assertEqual(es[0]["county"], "Jefferson")
        self.assertEqual(es[0]["species"], ["Cutthroat Trout"])
        self.assertEqual(es[0]["quantity"], 50)
        self.assertEqual(es[0]["date"], "2026-12-17")

    def test_wa_identical_rows_are_kept(self):
        row = json.loads((FX / "wa.json").read_text())[0]
        es = fetch.parse_wa([row, dict(row)])
        self.assertEqual(len({e["id"] for e in es}), 2)

    def test_wa_schema_change_is_detected(self):
        row = json.loads((FX / "wa.json").read_text())[0]
        row.pop("number_released")
        with self.assertRaises(fetch.SchemaError):
            fetch.parse_wa([row])

    def test_ct(self):
        es = fetch.parse_ct(json.loads((FX / "ct_streams.json").read_text()))
        self.assertEqual(len(es), 15)
        self.assertEqual(es[0]["water"], "Naugatuck River (Lower)")
        self.assertEqual(es[0]["date"], "2026-12-02")  # 1796169600000 ms
        self.assertEqual(es[0]["county"], "New Haven")
        self.assertEqual(es[0]["water_type"], "River/stream")
        with self.assertRaises(fetch.SchemaError):
            fetch.parse_ct({"error": {"code": 400}})

    def test_merge_replaces_window_and_keeps_history(self):
        old = [fetch.make_entry("va", "A", "X", ["R"], "2026-01-01", None, "u"),
               fetch.make_entry("va", "B", "X", ["R"], "2026-12-10", None, "u")]
        new = [fetch.make_entry("va", "C", "X", ["R"], "2026-12-12", None, "u")]
        merged = fetch.merge(old, new, "2026-12-01", "2025-01-01")
        self.assertEqual([e["water"] for e in merged], ["C", "A"])  # B was inside the window and is gone


class FeedTests(unittest.TestCase):
    def test_ics_fold(self):
        line = "SUMMARY:" + "é" * 80
        folded = build.ics_fold(line)
        for part in folded.split("\r\n"):
            self.assertLessEqual(len(part.encode()), 75)
        self.assertEqual(folded.replace("\r\n ", ""), line)

    def test_icons_are_png(self):
        for n in (192, 512):
            self.assertEqual(icons.png_size(icons.png_bytes(n)), (n, n))


def write_geo(d: Path) -> Path:
    """Tiny hand-made geo dir: two same-named lakes in one county, one stream, one agency reach."""
    d.mkdir(parents=True, exist_ok=True)
    rows = [["Teal Lake", "Lake", "Jefferson", 47.98, -122.82, "1"],
            ["Green Lake", "Lake", "Okanogan", 48.10, -119.60, "2"],
            ["Green Lake", "Lake", "Okanogan", 48.90, -119.20, "3"],
            ["Bear Creek", "Stream", "Jefferson", 47.90, -122.90, "4"],
            ["Blue Lake", "Lake", "Grant", 47.55, -119.45, "5"]]
    (d / "gnis_wa.json").write_text(json.dumps({"rows": rows}))
    feats = [{"name": "North River (Gorge)", "county": "Augusta", "kind": "line", "lat": 38.33, "lon": -79.25,
              "coords": [[[38.32, -79.26], [38.33, -79.25], [38.34, -79.24]]]}]
    (d / "agency_va.json").write_text(json.dumps({"label": "VA DWR map", "features": feats}))
    return d


class GeoTests(unittest.TestCase):
    def setUp(self):
        geo.gnis_index.cache_clear()
        geo.agency_index.cache_clear()
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.g = str(write_geo(self.dir / "geo"))

    def test_name_keys_expand_wdfw_abbreviations(self):
        self.assertEqual(geo.name_keys("wa", "TEAL LK (JEFF)")[0], "teal lake")
        self.assertIn("little beaver lake", geo.name_keys("wa", "BEAVER LK LTL (OKAN)"))
        self.assertEqual(geo.county_key("City of Hampton"), geo.county_key("Hampton (city)"))
        self.assertEqual(geo.county_key("Jefferson County"), "jefferson")

    def test_pretty_name(self):
        self.assertEqual(geo.pretty_name("wa", "TEAL LK (JEFF)"), "Teal Lake")
        self.assertEqual(geo.pretty_name("wa", "BEAVER LK LTL (OKAN)"), "Little Beaver Lake")
        self.assertEqual(geo.pretty_name("va", "North River (Gorge)"), "North River (Gorge)")

    def test_gnis_needs_name_and_county(self):
        hit = geo.locate("wa", "TEAL LK (JEFF)", "Jefferson", self.g)
        self.assertEqual((hit["precision"], hit["lat"]), ("gnis", 47.98))
        self.assertIsNone(geo.locate("wa", "TEAL LK (KING)", "King", self.g))  # right name, wrong county

    def test_gnis_rejects_ambiguous_and_streams(self):
        self.assertIsNone(geo.locate("wa", "GREEN LK (OKAN)", "Okanogan", self.g))  # two Green Lakes 90 km apart
        self.assertIsNone(geo.locate("wa", "BEAR CR (JEFF)", "Jefferson", self.g))  # stream points sit at the mouth

    def test_agency_point_wins_and_event_suffix_is_ignored(self):
        hit = geo.locate("va", "North River (Gorge)", "Augusta", self.g)
        self.assertEqual(hit["precision"], "agency")
        self.assertEqual(geo.canonical_water("va", "Braley Pond (Double stocking)"), "Braley Pond")

    def test_representative_point(self):
        self.assertEqual(geo.representative_point({"x": -79.1, "y": 38.2}), (38.2, -79.1))
        line = {"paths": [[[-79.0, 38.0], [-79.1, 38.1], [-79.2, 38.2]]]}
        self.assertEqual(geo.representative_point(line), (38.1, -79.1))
        self.assertIsNone(geo.representative_point(None))

    def test_parse_va_geometry(self):
        geom = fetch.parse_va_geometry(json.loads((FX / "va_geo_lakes.json").read_text()),
                                       json.loads((FX / "va_geo_reaches.json").read_text()))
        self.assertGreater(len(geom["features"]), 0)
        for f in geom["features"]:
            self.assertTrue(36 < f["lat"] < 40 and -84 < f["lon"] < -75, f)
        with self.assertRaises(fetch.SchemaError):
            fetch.parse_va_geometry({"error": {"code": 400}}, {"features": []})

    def test_ct_geometry_is_merged_per_site(self):
        payload = {"features": [
            {"attributes": {"STOCKING_TABLE_NAME": "Farmington River", "STOCKING_TABLE_COUNTY": "Hartford"},
             "geometry": {"paths": [[[-72.9, 41.9], [-72.95, 41.92]]]}},
            {"attributes": {"STOCKING_TABLE_NAME": "Farmington River", "STOCKING_TABLE_COUNTY": "Hartford"},
             "geometry": {"paths": [[[-72.95, 41.92], [-73.0, 41.95], [-73.05, 41.97]]]}}]}
        merged = fetch.merge_shapes(fetch.arcgis_shapes(payload, "STOCKING_TABLE_NAME", "STOCKING_TABLE_COUNTY"))
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]["coords"]), 2)


class SiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.data = cls.tmp / "data"
        cls.data.mkdir()
        shutil.copytree(HERE.parent / "data" / "geo", cls.data / "geo")  # GNIS, Census counties, agency shapes
        for k, es in fixture_entries().items():
            doc = {"entries": es, "meta": {"status": "ok", "last_success": NOW.isoformat(), "last_attempt": NOW.isoformat()}}
            (cls.data / f"{k}.json").write_text(json.dumps(doc))
        cls.out = cls.tmp / "site"
        cls.res = build.build(cls.out, data_dir=cls.data, now=NOW, ship_src=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def fresh_copy(self):
        d = Path(tempfile.mkdtemp()) / "site"
        shutil.copytree(self.out, d)
        self.addCleanup(shutil.rmtree, d.parent)
        return d

    def test_valid_site(self):
        errors, stats = validate.validate(self.out, self.data)
        self.assertEqual(errors, [])
        self.assertGreater(stats["rss_items"], 0)
        self.assertGreater(stats["ics_events"], 0)
        self.assertEqual(stats["manifest_icons"], ["192x192", "512x512"])

    def test_state_page_seo_and_pwa_bits(self):
        h = (self.out / "va" / "index.html").read_text()
        self.assertIn("<title>VA Trout Stocking Schedule 2026, updated daily</title>", h)
        self.assertIn("application/ld+json", h)
        self.assertIn("verify with the agency before you go", h)
        self.assertIn("Last updated:", h)
        self.assertIn("Subscribe in your calendar", h)
        self.assertIn("Add to home screen", h)
        self.assertIn("tungchinlee.github.io/coloring-pages/", h)
        self.assertIn("AFFILIATE PLACEHOLDER", h)

    def test_robots_and_llms_txt(self):
        robots = (self.out / "robots.txt").read_text()
        self.assertEqual(validate.check_robots(robots), [])
        self.assertIn("no group for OAI-SearchBot", " ".join(validate.check_robots(robots.replace("User-agent: OAI-SearchBot\n", ""))))
        self.assertIn("Disallow", " ".join(validate.check_robots(robots.replace("Allow: /\n\nUser-agent: *", "Allow: /\nDisallow: /va/\n\nUser-agent: *"))))
        llms = (self.out / "llms.txt").read_text()
        self.assertEqual(validate.check_llms(llms, self.out), [])
        for k in ("va", "wa", "ct"):
            self.assertIn(f"{build.config.BASE_URL}/{k}/this-week/", llms)
        d = self.fresh_copy()
        shutil.rmtree(d / "about")
        self.assertTrue(any("llms.txt: broken link" in e for e in validate.check_llms(llms, d)))
        (d / "robots.txt").unlink()
        errors, _ = validate.validate(d, self.data)
        self.assertIn("robots.txt missing", errors)

    def test_state_page_answers_first_and_jsonld_has_no_nulls(self):
        h = (self.out / "va" / "index.html").read_text()
        self.assertRegex(h, r"</h1><p class=\"answer\">\d+ trout stockings? reported in Virginia in the last 7 days\. Most recent: <a ")
        for f in self.out.rglob("*.html"):
            self.assertNotIn(": null", f.read_text(), f)
        self.assertTrue(validate._has_null({"a": [{"b": None}]}))
        self.assertFalse(validate._has_null({"name": "Conconully Lake"}))

    def test_this_week(self):
        h = (self.out / "va" / "this-week" / "index.html").read_text()
        self.assertIn("North River (Gorge)", h)  # Dec 18 is within Dec 15-21

    def test_health_flags_failed_state(self):
        st = build.State("ct", {"entries": [], "meta": {"status": "failed", "error": "boom",
                                                        "last_success": "2026-12-01T00:00:00+00:00"}}, NOW)
        rep = build.health([st], NOW)["states"]["CT"]
        self.assertEqual(rep["status"], "fail")
        self.assertTrue(any("FETCH FAILED" in p for p in rep["problems"]))
        self.assertTrue(any("STALE" in p for p in rep["problems"]))

    def test_validate_catches_broken_link(self):
        d = self.fresh_copy()
        victim = next((d / "wa" / "water").iterdir())
        shutil.rmtree(victim)
        errors, _ = validate.validate(d, self.data)
        self.assertTrue(any("broken link" in e for e in errors))

    def test_validate_catches_bad_ics_and_rss(self):
        d = self.fresh_copy()
        (d / "va" / "calendar.ics").write_text("BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nEND:VCALENDAR\n")
        (d / "va" / "feed.xml").write_text("<rss><channel><title>x</title>")
        errors, _ = validate.validate(d, self.data)
        self.assertTrue(any("calendar.ics" in e for e in errors))
        self.assertTrue(any("RSS not well-formed" in e for e in errors))

    def test_validate_catches_bad_manifest_and_sw(self):
        d = self.fresh_copy()
        m = json.loads((d / "manifest.webmanifest").read_text())
        m["display"] = "browser"
        m["start_url"] = "/"
        (d / "manifest.webmanifest").write_text(json.dumps(m))
        (d / "assets" / "icon-512.png").write_bytes(icons.png_bytes(64))
        sw = (d / "sw.js").read_text() + '\nself.addEventListener("push", () => {});\n'
        (d / "sw.js").write_text(sw.replace('"/trout-stocking/offline/"]', '"/trout-stocking/nope/"]'))
        errors, _ = validate.validate(d, self.data)
        joined = "\n".join(errors)
        self.assertIn("display must be standalone", joined)
        self.assertIn("start_url", joined)
        self.assertIn("icon-512.png is not a 512x512 PNG", joined)
        self.assertIn("push notifications are not allowed", joined)

    def test_validate_catches_empty_state(self):
        data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data)
        for f in self.data.glob("*.json"):
            shutil.copy(f, data / f.name)
        (data / "ct.json").write_text(json.dumps({"entries": []}))
        errors, _ = validate.validate(self.out, data)
        self.assertIn("CT: no entries in ct.json", errors)

    def test_map_data_and_pages(self):
        doc = json.loads((self.out / "map" / "wa.json").read_text())
        self.assertTrue(doc["waters"])
        self.assertTrue(any("ll" in w and w["p"] == "gnis" for w in doc["waters"]))
        self.assertIn('id="map-app"', (self.out / "index.html").read_text())
        csp = (self.out / "index.html").read_text()
        self.assertIn("img-src 'self' data: https://tile.openstreetmap.org", csp)

    def test_unsold_sponsor_slot_and_advertise_page(self):
        home = (self.out / "index.html").read_text()
        self.assertEqual(home.count('class="sponsor sponsor--open"'), 1)
        self.assertIn("Your brand here", home)
        self.assertIn("/advertise/", (self.out / "va" / "index.html").read_text())
        adv = (self.out / "advertise" / "index.html").read_text()
        self.assertIn("New site, traffic numbers coming soon", adv)
        self.assertIn(build.config.SPONSOR_PRICE, adv)
        self.assertEqual('class="btn" href="https://' in adv, bool(build.config.GUMROAD_SPONSOR_URL))
        self.assertNotRegex(adv, r"\d[\d,]* (page ?views|visitors|monthly readers)")

    def test_live_sponsor_is_built_and_validated(self):
        data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data)
        for f in self.data.glob("*.json"):
            shutil.copy(f, data / f.name)
        shutil.copytree(self.data / "geo", data / "geo")
        sp = dict(SponsorTests.SAMPLE[1], end="2027-01-10")
        (data / "sponsors.json").write_text(json.dumps([sp]))
        out = data.parent / (data.name + "-site")
        self.addCleanup(shutil.rmtree, out, True)
        orig = SP.LOGO_DIR
        logo_dir = data / "logos"
        logo_dir.mkdir()
        (logo_dir / "x.png").write_bytes(icons.png_bytes(32))
        SP.LOGO_DIR = logo_dir
        self.addCleanup(setattr, SP, "LOGO_DIR", orig)
        build.build(out, data_dir=data, now=NOW, ship_src=False)
        build._SPONSOR = None
        home = (out / "index.html").read_text()
        self.assertIn('rel="sponsored noopener"', home)
        self.assertNotIn("Your brand here", home)
        (out / "assets" / "sponsors").mkdir(exist_ok=True)
        (out / "assets" / "sponsors" / "x.png").write_bytes(icons.png_bytes(32))
        errors, _ = validate.validate(out, data)
        self.assertEqual([e for e in errors if "sponsor" in e.lower()], [])
        bad = out / "about" / "index.html"
        bad.write_text(bad.read_text().replace("</main>", '<a class="sponsor__link" href="https://x.test">x</a></main>'))
        errors, _ = validate.validate(out, data)
        self.assertTrue(any("rel=" in e for e in errors))

    def test_validate_catches_map_violations(self):
        out = self.fresh_copy()
        js = out / "assets" / "app.js"
        js.write_text(js.read_text().replace("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                                             "https://a.tile.example.com/{z}/{x}/{y}.png"))
        page = out / "about" / "index.html"
        page.write_text(page.read_text().replace("</body>", '<script>alert(1)</script><p style="color:red">x</p></body>'))
        mp = out / "map" / "wa.json"
        doc = json.loads(mp.read_text())
        w = next(w for w in doc["waters"] if "ll" in w)
        w["ll"] = [10.0, 10.0]
        mp.write_text(json.dumps(doc))
        errors, _ = validate.validate(out, self.data)
        joined = "\n".join(errors)
        self.assertIn("unexpected tile URL", joined)
        self.assertIn("inline", joined)
        self.assertIn("style", joined)
        self.assertIn("is outside WA", joined)


class SponsorTests(unittest.TestCase):
    SAMPLE = [
        {"name": "Old Shop", "url": "https://old.test", "logo": "x.png", "line": "Gone", "start": "2026-11-01", "end": "2026-12-01"},
        {"name": "Fly Co", "url": "https://fly.test/?a=1&b=2", "logo": "x.png", "line": "Hand-tied trout flies",
         "start": "2026-12-01", "end": "2026-12-23"},
        {"name": "Later", "url": "https://later.test", "logo": "x.png", "line": "Soon", "start": "2027-01-01", "end": "2027-01-30"},
    ]
    TODAY = dt.date(2026, 12, 21)

    def test_active_prune_ending_soon(self):
        self.assertEqual(SP.active(self.SAMPLE, self.TODAY)["name"], "Fly Co")
        self.assertIsNone(SP.active(self.SAMPLE, dt.date(2026, 12, 25)))
        kept, removed = SP.prune(self.SAMPLE, self.TODAY)
        self.assertEqual([s["name"] for s in removed], ["Old Shop"])
        self.assertEqual([s["name"] for s in SP.ending_soon(kept, self.TODAY)], ["Fly Co"])

    def test_problems(self):
        bad = [{"name": "A", "url": "http://a.test", "logo": "../a.png", "line": "x" * 61, "start": "2026-12-02", "end": "2026-12-01"}, {"name": "B"}]
        probs = "\n".join(SP.problems(bad))
        for want in ("https", "longer than", "logo", "end is before start", "missing"):
            self.assertIn(want, probs)

    def test_card_live_and_placeholder(self):
        live = build.sponsor_card(self.SAMPLE[1])
        self.assertIn(">Sponsored<", live)
        self.assertIn('rel="sponsored noopener"', live)
        self.assertIn('href="https://fly.test/?a=1&amp;b=2"', live)
        self.assertIn("/assets/sponsors/x.png", live)
        self.assertNotIn("style=", live)

    def test_daily_removes_expired_and_warns(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        p = d / "sponsors.json"
        p.write_text(json.dumps(self.SAMPLE))
        out = "\n".join(daily.sponsor_report(self.TODAY, p))
        self.assertIn("removed (ended 2026-12-01): Old Shop", out)
        self.assertIn("WARN ends 2026-12-23", out)
        self.assertEqual([s["name"] for s in json.loads(p.read_text())], ["Fly Co", "Later"])


if __name__ == "__main__":
    unittest.main()
