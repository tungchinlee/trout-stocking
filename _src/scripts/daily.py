#!/usr/bin/env python3
"""Daily routine: fetch -> build -> validate -> health report.

Exit codes: 0 = all good; 1 = site is valid but a state's fetch failed or is stale
(publish it, but alert); 2 = validation failed (do not publish).
The site is always built from the last good data when one state fails.

    python scripts/daily.py                # normal daily run
    python scripts/daily.py --skip-fetch   # rebuild from data/ only
    python scripts/daily.py --out .        # used by the GitHub Action inside the deploy repo
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402
import config  # noqa: E402
import fetch  # noqa: E402
import sponsors as SP  # noqa: E402
import validate  # noqa: E402


def sponsor_report(today: dt.date | None = None, path: Path = SP.PATH) -> list[str]:
    """Remove expired sponsors from data/sponsors.json; warn when one ends within 3 days."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    kept, removed = SP.prune(SP.load(path), today)
    if removed:
        SP.save(kept, path)
    lines = [f"removed (ended {s['end']}): {s['name']}" for s in removed]
    lines += [f"WARN ends {s['end']} (within 3 days): {s['name']}, ask about renewal" for s in SP.ending_soon(kept, today)]
    live = [s for s in kept if SP.is_active(s, today)]
    lines.append(f"{len(live)} active, {len(kept) - len(live)} scheduled")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=config.DEFAULT_OUT)
    ap.add_argument("--days", type=int, default=fetch.DEFAULT_DAYS)
    ap.add_argument("--skip-fetch", action="store_true")
    a = ap.parse_args(argv)
    out = a.out.resolve()

    if not a.skip_fetch:
        for st, msg in fetch.run(list(config.STATES), a.days).items():
            print(f"[fetch] {st.upper()}: {msg}")

    for line in sponsor_report():
        print(f"[sponsors] {line}")

    res = build.build(out)
    print(f"[build] {res['pages']} pages -> {out}")

    errors, stats = validate.validate(out)
    print("[validate] " + json.dumps(stats))
    for e in errors[:30]:
        print("[validate] ERROR " + e)

    rep = res["health"]
    (config.DATA_DIR / "health.json").write_text(json.dumps(rep, indent=1) + "\n")
    print("[health]")
    bad = False
    for code, h in rep["states"].items():
        flag = h["status"].upper()
        print(f"  {code}: {flag:4} entries={h['entries']} waters={h['waters']} this_week={h['this_week']} "
              f"newest={h['newest_stocking']} last_success={h['last_success']}")
        for p in h["problems"] + h["warnings"]:
            print(f"      - {p}")
        bad |= h["status"] == "fail"
    print(f"[daily] validate={'OK' if not errors else 'FAILED'} fetch_health={'FLAGGED' if bad else 'OK'}")
    return 2 if errors else (1 if bad else 0)


if __name__ == "__main__":
    sys.exit(main())
