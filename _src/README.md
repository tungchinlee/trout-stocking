# Trout stocking schedules (static site)

Aggregates official trout stocking reports from several US states into one static site:
a page per state (most recent first), a "stocked this week" page per state, a page per water
with its history, and RSS + iCalendar feeds for every state and every water.
Installable as a PWA (manifest + service worker, offline copy of the last-viewed pages).

Live URL (after deploy): https://tungchinlee.github.io/trout-stocking/

Pure Python 3.9+ standard library. No dependencies, no tracking, no forms.

## Sources

| State | Agency | Endpoint | Format | Requests/day |
|---|---|---|---|---|
| VA | Virginia DWR | `https://dwr.virginia.gov/fishing/trout-stocking-schedule/?start_date=…&end_date=…` | HTML table | 1 |
| WA | WDFW via data.wa.gov | `https://data.wa.gov/resource/6fex-3r7d.json` (WDFW-Fish Plants, `species_type='Trout/Kokanee'`) | Socrata JSON | 1 |
| CT | CT DEEP | ArcGIS FeatureServer `Connecticut_Stocked_Streams` + `Connecticut_Stocked_Lakes` | ArcGIS REST JSON | 2 |

Every page links back to the agency and says "verify before you go". CT only publishes the latest
stocking date per site (no species/counts), so CT history builds up from our daily snapshots.

## Layout

```
scripts/config.py     state registry, BASE_URL, thresholds
scripts/fetch.py      fetch + parse -> data/<state>.json  (fields: water, county, species, date, quantity, source_url)
scripts/build.py      data/ -> dist/ (pages, feeds, sitemap, manifest, sw.js, icons, health.json)
scripts/icons.py      draws the fish icon PNGs (stdlib only)
scripts/validate.py   links, per-state entries, RSS/ICS/sitemap well-formed, JSON-LD, manifest + service worker
scripts/daily.py      fetch -> build -> validate -> health report
scripts/geo.py        name/county normalisation and the location resolver (agency map -> USGS GNIS lakes -> county)
scripts/geo_prep.py   one-off: download GNIS (VA, WA) + Census counties -> data/geo/
web/app.css, app.js   map UI (vanilla JS, no build step), copied to dist/assets/
vendor/               Leaflet 1.9.4 (BSD-2-Clause) + Leaflet.markercluster 1.5.3 (MIT), with their licence files
tests/                unittest suite; parsers run on saved fixtures in tests/fixtures/
```

## Maps

Each water gets a location from the best source available, and the label says which:

| Label | Source | Used for |
|---|---|---|
| `agency` | VA DWR stocked trout waters map (ArcGIS FeatureServer, layers 0 + 1; refreshed when older than 7 days) and CT DEEP's stocking layers (`returnGeometry=true`, with each daily fetch) | same site name and county |
| `agency-approx` | same agency map, but several sections share the name | shown dashed |
| `gnis` | USGS GNIS Domestic Names, public domain (`data/geo/gnis_*.json`) | lakes/reservoirs only, name AND county must match and be unique in that county |
| none | Census cartographic boundary counties 2021, 1:5M (`data/geo/counties_*.json`) | county shading + lists |

GNIS stream points mark the stream mouth; against VA DWR's reaches they were 0.6-35.6 km off (median 4 km, 79 streams),
so streams are never placed from GNIS. 2021 counties are used because CT DEEP still reports the old CT counties.

Base map: `https://tile.openstreetmap.org/{z}/{x}/{y}.png` under the OSMF tile usage policy: attribution on every map,
normal Referer (no restrictive Referrer-Policy), no prefetch, and `sw.js` never caches cross-origin requests (no offline tiles).
The CSP allows only that tile host. "Near me" calls `navigator.geolocation` only from the button's click handler;
distances are computed in the browser.

Refresh GNIS/counties (rarely needed): `python3 scripts/geo_prep.py` (or `--from DIR` with already downloaded zips).

## Daily routine

```
python3 scripts/daily.py               # fetch (45-day window), build, validate, print health
python3 scripts/daily.py --skip-fetch  # rebuild from data/ only
python3 scripts/fetch.py --days 400    # one-off backfill
python3 -m unittest discover -s tests -v
```

Exit codes: `0` all good, `1` site valid but a state failed to fetch or is stale (site still built from the
last good data, page shows a warning), `2` validation failed (don't publish).

Health rules (also written to `data/health.json` and `dist/health.json`):
- FAIL: last fetch raised (HTTP error, or the parser detected a format change), or no successful fetch in 36 h.
- WARN: newest stocking is more than 30 days old (off-season, or the source stopped updating).

## Deploy and the daily GitHub Action

The deploy repo is `dist/` itself. `build.py` copies the source (`scripts/`, `tests/`, `data/`, this README)
into `dist/_src/` and the workflow into `dist/.github/workflows/daily.yml`, so the repo can rebuild itself.

The workflow runs once a day: `python _src/scripts/daily.py --out .`, commits the refreshed pages and
`_src/data/` back to `main`, then deploys with `actions/deploy-pages`. A plain push from the workflow is not
enough: GitHub's docs say commits pushed with `GITHUB_TOKEN` do not trigger a branch-based Pages build.
So after the first deploy, switch Pages to "GitHub Actions" as the source:

```
gh api -X PUT repos/tungchinlee/trout-stocking/pages -f build_type=workflow
gh workflow run daily-update -R tungchinlee/trout-stocking
```

## Adding a state

Add an entry to `STATES` in `config.py`, a `fetch_<st>` + `parse_<st>` in `fetch.py` (raise `SchemaError` when
the format looks different), a fixture in `tests/fixtures/`, and a parser test. Only add a state when its
robots.txt allows the path, its terms don't forbid reuse, and it needs no login or bot challenge.

## Sponsor slot

One "Sponsored" card in the map panel (home + state maps); "Your brand here" with a link to `/advertise/` while unsold.
Sponsors live in `data/sponsors.json` (format in `scripts/sponsors.py`), logos in `web/sponsors/` (served from our origin, so the
CSP stays `img-src 'self'`). The build shows the entry whose start..end covers the build date; links are `rel="sponsored noopener"`
(validate checks it). `config.py`: the Buy button on `/advertise/` shows only when `GUMROAD_SPONSOR_URL` is set.
`daily.py` (and so the daily Action) drops expired sponsors and prints a WARN 3 days before one ends.

## Affiliate

There is only a commented placeholder (`AFFILIATE PLACEHOLDER` in `build.py`). No affiliate accounts exist.
