#!/usr/bin/env python3
"""Generate the God View icons (favicon, phone home-screen icons, web-app manifest icons) into ./icons. Needs Pillow; run only when the design changes.

Design: black tile, a cyan scan-lined globe, a tilted orbit ring (its far half dim, near half green) and one bright node. Readable at 16 px.
"""
import math
import struct
import zlib
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "icons"
CYAN, GREEN, WHITE = (56, 232, 255), (70, 255, 126), (225, 255, 255)
TILT = math.radians(-24)


def ring_points(cx, cy, rx, ry, a0, a1, steps=180):
    pts = []
    for i in range(steps + 1):
        t = a0 + (a1 - a0) * i / steps
        x, y = rx * math.cos(t), ry * math.sin(t)
        pts.append((cx + x * math.cos(TILT) - y * math.sin(TILT), cy + x * math.sin(TILT) + y * math.cos(TILT)))
    return pts


def stroke(img, pts, color, alpha, width):
    """Draw a smooth, evenly thick line by stamping round dots along it (no jagged joins); `alpha` applies to the whole stroke at once."""
    mask = Image.new("L", img.size, 0)
    md = ImageDraw.Draw(mask)
    r = width / 2
    for x, y in pts:
        md.ellipse((x - r, y - r, x + r, y + r), fill=255)
    img.paste(color, mask=mask.point(lambda v: v * alpha // 255))


def draw(size, scale=1.0, ss=4):
    """Render one icon: `scale` shrinks the artwork towards the centre (for maskable icons), `ss` is the supersampling factor."""
    S = size * ss
    img = Image.new("RGB", (S, S), (0, 0, 0))
    cx = cy = S / 2
    k = S * scale
    d = ImageDraw.Draw(img, "RGBA")
    rx, ry, w = 0.43 * k, 0.15 * k, max(2, 0.04 * k)
    # far half of the ring (behind the globe): dim
    stroke(img, ring_points(cx, cy, rx, ry, math.pi, 2 * math.pi, 400), GREEN, 95, w)
    # the globe: lit from the upper left, built from nested discs
    r = 0.27 * k
    for i in range(70, -1, -1):
        f = i / 70
        rr = r * (0.18 + 0.82 * f)
        ox, oy = -0.30 * r * (1 - f), -0.34 * r * (1 - f)
        lum = 0.30 + 0.70 * (1 - f) ** 1.3
        d.ellipse((cx + ox - rr, cy + oy - rr, cx + ox + rr, cy + oy + rr), fill=tuple(int(c * lum) for c in CYAN) + (255,))
    # scanlines across the globe give the terminal feel
    step = max(3.0, 0.062 * k)
    y = cy - r + step * 0.5
    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    while y < cy + r:
        md.rectangle((cx - r - 2, y, cx + r + 2, y + step * 0.34), fill=150)
        y += step
    disc = Image.new("L", (S, S), 0)
    ImageDraw.Draw(disc).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    bars = Image.composite(mask, Image.new("L", (S, S), 0), disc)
    img.paste((0, 0, 0), mask=bars)
    d = ImageDraw.Draw(img, "RGBA")
    # near half of the ring (in front): bright
    stroke(img, ring_points(cx, cy, rx, ry, 0, math.pi, 400), GREEN, 255, w)
    # one bright node on the near arc, with a soft glow
    nx, ny = ring_points(cx, cy, rx, ry, math.radians(50), math.radians(50), 1)[0]
    for gr, ga in ((0.085, 40), (0.062, 90)):
        d.ellipse((nx - gr * k, ny - gr * k, nx + gr * k, ny + gr * k), fill=WHITE + (ga,))
    nr = 0.042 * k
    d.ellipse((nx - nr, ny - nr, nx + nr, ny + nr), fill=WHITE + (255,))
    return img.resize((size, size), Image.LANCZOS)


def ico(png_path, dest):
    """A one-image .ico that wraps a PNG (every current browser reads it)."""
    data = Path(png_path).read_bytes()
    w, h = struct.unpack(">II", data[16:24])
    head = struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32, len(data), 22)
    Path(dest).write_bytes(head + data)


def main():
    OUT.mkdir(exist_ok=True)
    for name, size, scale in (("favicon-16.png", 16, 1.0), ("favicon-32.png", 32, 1.0), ("apple-touch-icon.png", 180, 1.0),
                              ("icon-192.png", 192, 1.0), ("icon-512.png", 512, 1.0), ("icon-maskable-512.png", 512, 0.78)):
        draw(size, scale, ss=8 if size <= 64 else 4).save(OUT / name, optimize=True)
    ico(OUT / "favicon-32.png", OUT / "favicon.ico")
    print("wrote", ", ".join(sorted(p.name for p in OUT.iterdir())))


if __name__ == "__main__":
    main()
