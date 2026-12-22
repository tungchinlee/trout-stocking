"""Sponsor slot: data/sponsors.json -> the "Sponsored" card in the map panel, and the daily expiry check.

data/sponsors.json is a list of:
  {"name": "Brand", "url": "https://...", "logo": "brand.png", "line": "One line, 60 characters max",
   "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
`logo` is a file in web/sponsors/ (copied to <out>/assets/sponsors/, served from our own origin so the CSP
stays img-src 'self'). start and end are inclusive. One slot: if two overlap, the earlier start wins.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import config

PATH = config.DATA_DIR / "sponsors.json"
LOGO_DIR = config.ROOT / "web" / "sponsors"
LINE_MAX = 60
REQUIRED = ("name", "url", "logo", "line", "start", "end")


def load(path: Path = PATH) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save(items: list[dict], path: Path = PATH) -> None:
    path.write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def is_active(s: dict, today: dt.date) -> bool:
    return _d(s["start"]) <= today <= _d(s["end"])


def active(items: list[dict], today: dt.date) -> dict | None:
    live = sorted((s for s in items if is_active(s, today)), key=lambda s: s["start"])
    return live[0] if live else None


def prune(items: list[dict], today: dt.date) -> tuple[list[dict], list[dict]]:
    """-> (kept, removed): entries whose end date has passed are removed."""
    return [s for s in items if _d(s["end"]) >= today], [s for s in items if _d(s["end"]) < today]


def ending_soon(items: list[dict], today: dt.date, days: int = 3) -> list[dict]:
    return [s for s in items if 0 <= (_d(s["end"]) - today).days <= days]


def problems(items: list[dict], logo_dir: Path | None = None) -> list[str]:
    logo_dir = logo_dir or LOGO_DIR
    out = []
    for i, s in enumerate(items):
        where = f"sponsors.json[{i}] {s.get('name', '?')}"
        missing = [k for k in REQUIRED if not s.get(k)]
        if missing:
            out.append(f"{where}: missing {', '.join(missing)}")
            continue
        if not s["url"].startswith("https://"):
            out.append(f"{where}: url must be https")
        if len(s["line"]) > LINE_MAX:
            out.append(f"{where}: line is longer than {LINE_MAX} characters")
        if not re.fullmatch(r"[a-z0-9._-]+\.(png|jpg|jpeg|webp|svg)", s["logo"]):
            out.append(f"{where}: logo must be a file name in web/sponsors/")
        elif not (logo_dir / s["logo"]).is_file():
            out.append(f"{where}: web/sponsors/{s['logo']} not found")
        try:
            if _d(s["end"]) < _d(s["start"]):
                out.append(f"{where}: end is before start")
        except ValueError:
            out.append(f"{where}: dates must be YYYY-MM-DD")
    return out
