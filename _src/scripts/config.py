"""Shared settings: paths, site URL, and the per-state source registry."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DEFAULT_OUT = ROOT / "dist"

BASE_URL = os.environ.get("BASE_URL", "https://tungchinlee.github.io/trout-stocking").rstrip("/")
# Path prefix the site is served under on GitHub Pages ("/trout-stocking").
BASE_PATH = "/" + BASE_URL.split("://", 1)[1].split("/", 1)[1] if BASE_URL.count("/") > 2 else ""

USER_AGENT = (
    "trout-stocking-aggregator/1.0 (+https://tungchinlee.github.io/trout-stocking/about/; "
    "static site, fetches each source once per day)"
)
SITE_NAME = "Trout Stocking Schedules"
FOOTER_LINK = "https://tungchinlee.github.io/coloring-pages/"

# Sponsor slot (see scripts/sponsors.py). The Buy button on /advertise/ shows only when this is set.
GUMROAD_SPONSOR_URL = "https://tungli.gumroad.com/l/trout-map-sponsor"
SPONSOR_PRICE = "US$15"
SPONSOR_DAYS = 30

# Keep this much history in data/<state>.json (days).
HISTORY_DAYS = 730
# A state is "stale" if its last successful fetch is older than this (hours).
STALE_FETCH_HOURS = 36
# Warn (not fail) when the newest stocking date is older than this (days): off-season or stalled source.
QUIET_DAYS = 30

STATES = {
    "va": {
        "code": "VA",
        "name": "Virginia",
        "tz": "America/New_York",
        "agency": "Virginia Department of Wildlife Resources (DWR)",
        "short": "VA DWR",
        "agency_url": "https://dwr.virginia.gov/",
        "source_page": "https://dwr.virginia.gov/fishing/trout-stocking-schedule/",
        "format": "HTML table (GET form with start_date/end_date)",
        "update_frequency": "Daily during the stocking season",
        "notes": "Species listed per stocking; DWR does not publish fish counts on this schedule.",
    },
    "wa": {
        "code": "WA",
        "name": "Washington",
        "tz": "America/Los_Angeles",
        "agency": "Washington Department of Fish and Wildlife (WDFW)",
        "short": "WDFW",
        "agency_url": "https://wdfw.wa.gov/",
        "source_page": "https://data.wa.gov/d/6fex-3r7d",
        "human_page": "https://wdfw.wa.gov/fishing/reports/stocking/trout-plants",
        "format": "Socrata JSON API (data.wa.gov dataset 6fex-3r7d, WDFW-Fish Plants)",
        "update_frequency": "Nightly (dataset metadata: Posting Frequency = Nightly)",
        "notes": "Only rows with species_type 'Trout/Kokanee' are shown. Counts are WDFW's reported number released.",
    },
    "ct": {
        "code": "CT",
        "name": "Connecticut",
        "tz": "America/New_York",
        "agency": "Connecticut Department of Energy and Environmental Protection (DEEP)",
        "short": "CT DEEP",
        "agency_url": "https://portal.ct.gov/deep",
        "source_page": "https://portal.ct.gov/deep/fishing/general-information/trout-stocking-maps",
        "map_page": "https://experience.arcgis.com/experience/6c0723c5e1174e0c85197d0caee20bc7/page/Page",
        "format": "ArcGIS REST FeatureServer (Connecticut_Stocked_Streams, Connecticut_Stocked_Lakes)",
        "update_frequency": "Daily when stocking occurs (per DEEP's map page)",
        "notes": "DEEP's map only exposes the most recent stocking date per site, without species or counts. "
                 "History on this site accumulates from our daily snapshots.",
    },
}
