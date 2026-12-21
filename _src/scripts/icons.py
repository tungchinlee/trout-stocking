"""Draw the app icon (a simple fish silhouette) as PNG using only the standard library."""
from __future__ import annotations

import struct
import zlib

BG = (31, 111, 74)        # site accent green
FISH = (232, 243, 236)
SPOT = (196, 120, 120)    # trout-ish pink spots
EYE = (27, 42, 34)


def _inside_rounded(x, y, s, r):
    cx = min(max(x, r), s - r)
    cy = min(max(y, r), s - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def fish_pixels(size: int) -> list[list[tuple[int, int, int, int]]]:
    s = float(size)
    bx, by, rx, ry = 0.44 * s, 0.5 * s, 0.30 * s, 0.15 * s       # body ellipse
    tail_x0, tail_x1, tail_h = 0.70 * s, 0.90 * s, 0.17 * s       # tail triangle
    eye = (0.24 * s, 0.47 * s, 0.025 * s)
    spots = [(0.42, 0.46), (0.52, 0.53), (0.60, 0.47), (0.35, 0.54)]
    rows = []
    for j in range(size):
        y = j + 0.5
        row = []
        for i in range(size):
            x = i + 0.5
            if not _inside_rounded(x, y, s, 0.18 * s):
                row.append((0, 0, 0, 0))
                continue
            c = BG
            in_body = ((x - bx) / rx) ** 2 + ((y - by) / ry) ** 2 <= 1
            t = (x - tail_x0) / (tail_x1 - tail_x0)
            in_tail = 0 <= t <= 1 and abs(y - by) <= tail_h * t
            if in_body or in_tail:
                c = FISH
                if in_body and any((x - sx * s) ** 2 + (y - sy * s) ** 2 <= (0.018 * s) ** 2 for sx, sy in spots):
                    c = SPOT
                if (x - eye[0]) ** 2 + (y - eye[1]) ** 2 <= eye[2] ** 2:
                    c = EYE
            row.append((*c, 255))
        rows.append(row)
    return rows


def png_bytes(size: int) -> bytes:
    raw = b"".join(b"\x00" + bytes(v for px in row for v in px) for row in fish_pixels(size))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def png_size(data: bytes) -> tuple[int, int] | None:
    """Return (width, height) if data is a PNG, else None."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])
