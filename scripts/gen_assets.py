#!/usr/bin/env python
"""Render favicon.svg, og-image.png and apple-touch-icon.png from the samples.

Run: python scripts/gen_assets.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"

BG = (5, 6, 8)
TX = (237, 237, 240)
MU = (160, 160, 170)
DIM = (107, 107, 118)
EM = (52, 211, 153)
CR = (251, 113, 133)
AM = (251, 191, 36)
HAIR = (255, 255, 255, 22)

FONT_SANS = "C:/Windows/Fonts/segoeui.ttf"
FONT_SANS_B = "C:/Windows/Fonts/segoeuib.ttf"
FONT_MONO = "C:/Windows/Fonts/consola.ttf"
FONT_MONO_B = "C:/Windows/Fonts/consolab.ttf"

DELAYS = [0, 10, 30, 60, 300, 600]


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def load_sniper() -> tuple[list[float], dict]:
    index = json.loads((ROOT / "samples" / "index.json").read_text(encoding="utf-8"))
    items = index.get("samples") or []
    entry = next((item for item in items if item.get("kind") == "sniper"), None)
    curve = [0.81, 0.19, -0.12, -0.11, -0.98, -1.98]
    if entry:
        payload = json.loads(
            (ROOT / "samples" / (entry.get("file") or f"{entry['wallet']}.json")).read_text(
                encoding="utf-8"
            )
        )
        by_delay = {
            int(row["delay"]): row.get("total_pct")
            for row in (payload.get("analysis") or {}).get("results") or []
            if row.get("delay") is not None
        }
        if all(by_delay.get(delay) is not None for delay in DELAYS):
            curve = [float(by_delay[delay]) for delay in DELAYS]
    return curve, entry or {}


def rounded(draw: ImageDraw.ImageDraw, box, radius, fill=None, outline=None, width=1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def wave_points(x: float, y: float, width: float, height: float) -> list[tuple[float, float]]:
    # Cubic matching the site mark: flat entry, steep middle, flat exit.
    p0, p1, p2, p3 = 0.12, 0.12, 0.88, 0.88
    points = []
    for step in range(41):
        t = step / 40
        u = 1 - t
        py = u**3 * p0 + 3 * u**2 * t * p1 + 3 * u * t**2 * p2 + t**3 * p3
        points.append((x + t * width, y + height * py))
    return points


def draw_dashes(draw, start, end, width, color, dash=4, gap=4):
    x1, y1 = start
    x2, y2 = end
    length = math.hypot(x2 - x1, y2 - y1)
    if not length:
        return
    dx, dy = (x2 - x1) / length, (y2 - y1) / length
    position = 0.0
    while position < length:
        start_t = position
        end_t = min(position + dash, length)
        draw.line(
            [(x1 + dx * start_t, y1 + dy * start_t), (x1 + dx * end_t, y1 + dy * end_t)],
            fill=color,
            width=width,
        )
        position += dash + gap


def smooth(points, steps=12):
    out = []
    for index in range(len(points) - 1):
        x0, y0 = points[index]
        x1, y1 = points[index + 1]
        for step in range(steps):
            t = step / steps
            eased = t * t * (3 - 2 * t)
            out.append((x0 + (x1 - x0) * eased, y0 + (y1 - y0) * eased))
    out.append(points[-1])
    return out


def breakeven(curve):
    for index in range(1, len(curve)):
        a, b = curve[index - 1], curve[index]
        if b <= 0 < a:
            span = a - b
            seconds = DELAYS[index - 1] + (a / span) * (DELAYS[index] - DELAYS[index - 1])
            return seconds
    return None


def og_image() -> Image.Image:
    width, height = 1200, 630
    image = Image.new("RGB", (width, height), BG)
    glow = Image.new("RGB", (width, height), BG)
    gdraw = ImageDraw.Draw(glow, "RGBA")
    gdraw.ellipse((-260, -320, 760, 460), fill=(251, 191, 36, 26))
    gdraw.ellipse((700, 180, 1400, 900), fill=(52, 211, 153, 12))
    glow = glow.filter(ImageFilter.GaussianBlur(90))
    image = Image.blend(image, glow, 0.55)
    draw = ImageDraw.Draw(image, "RGBA")

    for x in range(0, width, 40):
        draw.line([(x, 0), (x, height)], fill=(255, 255, 255, 8), width=1)
    for y in range(0, height, 40):
        draw.line([(0, y), (width, y)], fill=(255, 255, 255, 8), width=1)

    # logo
    rounded(draw, (60, 46, 108, 94), 13, fill=(255, 255, 255, 10), outline=(255, 255, 255, 34), width=1)
    points = wave_points(68, 54, 32, 32)
    draw.line(points, fill=TX, width=3, joint="curve")
    draw_dashes(draw, (68, 74), (100, 74), 1, (255, 255, 255, 70))
    draw.text((124, 54), "After", font=font(FONT_SANS_B, 30), fill=TX)
    draw.text((198, 54), "glow", font=font(FONT_SANS, 30), fill=MU)

    mono_14 = font(FONT_MONO, 14)
    draw.text((width - 60, 62), "afterglow.mk84.business", font=mono_14, fill=DIM, anchor="ra")

    draw.text((60, 146), "How much profit survives", font=font(FONT_SANS_B, 48), fill=TX)
    draw.text((60, 202), "when you copy a wallet late?", font=font(FONT_SANS_B, 48), fill=TX)
    draw.text(
        (60, 272),
        "Real Solana DEX trades, replayed at 0s–600s copy delays on 1-second CoinGecko candles.",
        font=font(FONT_SANS, 18),
        fill=MU,
    )

    curve, _ = load_sniper()
    be = breakeven(curve)
    stamp = "UNCOPYABLE"
    rounded(draw, (60, 322, 308, 372), 10, fill=(251, 113, 133, 18), outline=(251, 113, 133, 130), width=1)
    draw.ellipse((78, 342, 88, 352), fill=CR)
    draw.text((100, 334), stamp, font=font(FONT_MONO_B, 20), fill=CR)

    stats = [
        ("0s ENTRY", f"{curve[0]:+.2f}%", AM),
        ("30s DELAY", f"{curve[2]:+.2f}%", CR),
        ("BREAKEVEN", f"{be:.1f}s" if be else "—", CR),
    ]
    for index, (label, value, tone) in enumerate(stats):
        x = 60 + index * 190
        draw.text((x, 404), label, font=font(FONT_SANS_B, 12), fill=DIM)
        draw.text((x, 424), value, font=font(FONT_MONO_B, 34), fill=tone)

    # curve
    left, right, top, bottom = 640, 1140, 350, 514
    bound = 3.0
    x_at = lambda index: left + index * (right - left) / (len(DELAYS) - 1)
    y_at = lambda value: top + ((bound - value) / (2 * bound)) * (bottom - top)
    zero = y_at(0)
    draw_dashes(draw, (left, zero), (right, zero), 1, (255, 255, 255, 90))
    draw.text((left + 4, zero - 16), "0% breakeven", font=font(FONT_MONO, 11), fill=DIM)

    curve_points = [(x_at(index), y_at(value)) for index, value in enumerate(curve)]
    path = smooth(curve_points)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.line(path, fill=(237, 237, 240, 70), width=8, joint="curve")
    overlay = overlay.filter(ImageFilter.GaussianBlur(7))
    image = Image.alpha_composite(image.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(image, "RGBA")
    draw.line(path, fill=TX, width=3, joint="curve")
    for index, value in enumerate(curve):
        x, y = curve_points[index]
        color = EM if value >= 0 else CR
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=color)
        draw.ellipse((x - 9, y - 9, x + 9, y + 9), outline=(5, 6, 8, 255), width=3)
        draw.text((x, bottom + 12), f"{DELAYS[index]}s", font=font(FONT_MONO, 11), fill=DIM, anchor="ma")
    draw.text((left, top - 24), "SNIPER SAMPLE · RETURN BY COPY DELAY", font=font(FONT_SANS_B, 10), fill=DIM)

    draw.line([(60, 574), (width - 60, 574)], fill=(255, 255, 255, 20), width=1)
    draw.text((60, 590), "CoinGecko Onchain · 1s candles · frozen demo sample · read-only", font=font(FONT_SANS, 12), fill=DIM)
    draw.text((width - 60, 590), "Not financial advice", font=font(FONT_SANS, 12), fill=DIM, anchor="ra")
    return image.convert("RGB")


def touch_icon(size: int = 180) -> Image.Image:
    image = Image.new("RGB", (size, size), BG)
    draw = ImageDraw.Draw(image, "RGBA")
    rounded(draw, (4, 4, size - 4, size - 4), 38, fill=(13, 14, 19, 255), outline=(255, 255, 255, 30), width=2)
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-40, -60, size + 20, size), fill=(251, 191, 36, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(28))
    image = Image.alpha_composite(image.convert("RGBA"), glow)
    draw = ImageDraw.Draw(image, "RGBA")
    points = wave_points(38, 52, 104, 76)
    draw.line(points, fill=TX, width=9, joint="curve")
    draw_dashes(draw, (38, 96), (142, 96), 2, (255, 255, 255, 80), dash=6, gap=6)
    return image.convert("RGB")


def favicon_svg() -> str:
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
  <rect width="32" height="32" rx="9" fill="#050608"/>
  <rect x=".5" y=".5" width="31" height="31" rx="8.5" fill="rgba(255,255,255,.03)" stroke="rgba(255,255,255,.16)"/>
  <path d="M6 11c6 0 7 2.5 9.5 6s5 6 10.5 6" fill="none" stroke="#e8e8ec" stroke-width="2.6" stroke-linecap="round"/>
  <path d="M6 16.5h20" stroke="rgba(255,255,255,.34)" stroke-width="1.2" stroke-dasharray="2 2"/>
</svg>
"""


def main() -> None:
    WEB.mkdir(parents=True, exist_ok=True)
    og_image().save(WEB / "og-image.png", "PNG", optimize=True)
    touch_icon().save(WEB / "apple-touch-icon.png", "PNG", optimize=True)
    (WEB / "favicon.svg").write_text(favicon_svg(), encoding="utf-8")
    (WEB / "robots.txt").write_text(
        "User-agent: *\nAllow: /\nDisallow: /api/\n", encoding="utf-8"
    )
    print("wrote web/og-image.png, web/apple-touch-icon.png, web/favicon.svg, web/robots.txt")


if __name__ == "__main__":
    main()
