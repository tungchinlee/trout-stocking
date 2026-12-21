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
import fetch  # noqa: E402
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


class SiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.data = cls.tmp / "data"
        cls.data.mkdir()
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
        for f in self.data.iterdir():
            shutil.copy(f, data / f.name)
        (data / "ct.json").write_text(json.dumps({"entries": []}))
        errors, _ = validate.validate(self.out, data)
        self.assertIn("CT: no entries in ct.json", errors)


if __name__ == "__main__":
    unittest.main()
