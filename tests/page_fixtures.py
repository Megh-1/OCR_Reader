"""
Synthetic page images for the unit tests of orientation, quality and the VLM profile. Synthetic on purpose and ONLY for tests: no accuracy number is ever
taken from these (CLAUDE.md). The page is a block of ordinary mixed-case English text, which Tesseract's orientation detection reads reliably (an all-capitals
block of shuffled words does not), at 200 dpi A4 size like a real scan.
"""

from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

TEXT = (
    "The shipper declares that the particulars on the face hereof are correct and that insofar as any part of the consignment contains "
    "dangerous goods such part is properly described by name and is in proper condition for carriage by air according to the applicable "
    "dangerous goods regulations. Goods are accepted for carriage subject to the conditions of contract printed overleaf."
).split()

A4_200DPI = (1654, 2338)


def _font(size: int = 30) -> ImageFont.FreeTypeFont:
    for name in ("arial.ttf", "C:/Windows/Fonts/arial.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    raise RuntimeError("no TrueType font available for the page fixtures")


def text_page(size: tuple[int, int] = A4_200DPI, colour_mark: bool = False) -> Image.Image:
    """An upright page of text lines (greyscale; RGB with a red stamp block when `colour_mark`)."""
    img = Image.new("RGB" if colour_mark else "L", size, (255, 255, 255) if colour_mark else 255)
    draw = ImageDraw.Draw(img)
    font = _font(30)
    y, i = 90, 0
    while y < size[1] - 120:
        line = " ".join(TEXT[(i + k) % len(TEXT)] for k in range(12))
        draw.text((90, y), line, fill=(0, 0, 0) if colour_mark else 0, font=font)
        y += 48
        i += 5
    if colour_mark:
        draw.rectangle((size[0] - 420, 60, size[0] - 120, 160), fill=(200, 30, 30))
    return img


def to_png(img: Image.Image, dpi: int | None = 200) -> bytes:
    out = io.BytesIO()
    img.save(out, format="PNG", **({"dpi": (dpi, dpi)} if dpi else {}))
    return out.getvalue()


def turned_ccw(img: Image.Image, degrees: int) -> Image.Image:
    """The page as if it had been scanned turned counter-clockwise by 90/180/270 degrees (exact, no resampling)."""
    return img.rotate(degrees, expand=True, fillcolor=255 if img.mode == "L" else (255, 255, 255))


def skewed(img: Image.Image, degrees: float) -> Image.Image:
    """The page rotated by `degrees` (positive = counter-clockwise), the canvas kept, the uncovered corners white."""
    return img.rotate(degrees, resample=Image.BICUBIC, expand=False, fillcolor=255 if img.mode == "L" else (255, 255, 255))


def photographed(img: Image.Image, margin: int = 160, shrink: float = 0.9, tilt: float = 0.06) -> Image.Image:
    """The page laid on a dark table and photographed from a slight angle: the page's four corners are moved in a perspective, on a dark background."""
    rgb = np.array(img.convert("RGB"))
    h, w = rgb.shape[:2]
    canvas_w, canvas_h = int(w * shrink) + 2 * margin, int(h * shrink) + 2 * margin
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([
        [margin + tilt * w, margin], [margin + shrink * w, margin + tilt * h * 0.4],
        [margin + shrink * w, margin + shrink * h], [margin, margin + shrink * h - tilt * h * 0.4],
    ])
    matrix = cv2.getPerspectiveTransform(src, dst)
    table = np.full((canvas_h, canvas_w, 3), 35, np.uint8)
    warped = cv2.warpPerspective(rgb, matrix, (canvas_w, canvas_h), dst=table, borderMode=cv2.BORDER_TRANSPARENT)
    return Image.fromarray(warped)


def blurred(img: Image.Image, sigma: float) -> Image.Image:
    return Image.fromarray(cv2.GaussianBlur(np.array(img), (0, 0), sigma))


def darkened(img: Image.Image, factor: float) -> Image.Image:
    return Image.fromarray((np.array(img).astype(np.float32) * factor).astype(np.uint8))
