"""
CPU-only measurements of how good a raster page is, stored with its result so a person (and the benchmark) can see them.

    blur          variance of the Laplacian of the page at a fixed working size (1600 px long edge), so pages of different pixel sizes compare
    brightness    mean grey level, 5th and 95th percentile, and their difference (contrast)
    resolution    pixel size, the image's own dpi tag (None when absent) and an ESTIMATED dpi that assumes the long edge is an A4 page (11.69 in)
    skew          the angle the existing estimator (preprocessing.estimate_skew_angle) measures, and the method it used
    orientation   what OSD proposed (turn, confidence) and what was applied

The flags are ADVISORY. They never reject a page, never stop it being read and never touch a field's tier (approval is decided only by
grounding, the AWB rules and reader agreement). Their thresholds in app/config.py are UNCALIBRATED starting points: scripts/quality_report.py prints the
distribution of every measurement on a folder of pages so they can be set from data, and docs/page-quality.md says how. A page with a text layer is
a PDF render: only its size is measured, because sharpness, brightness and skew of a vector render say nothing about a scan.
"""

from __future__ import annotations

import io
from typing import Optional

import cv2
import numpy as np
from PIL import Image

from app import config
from app.modules.preprocessing import OrientationEstimate, SkewEstimate, estimate_skew_angle

WORKING_LONG_EDGE_PX = 1600
A4_LONG_EDGE_INCHES = 11.69


def _working(gray: np.ndarray) -> np.ndarray:
    scale = WORKING_LONG_EDGE_PX / max(gray.shape[:2])
    return cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale != 1.0 else gray


def sharpness(gray: np.ndarray) -> float:
    """Variance of the Laplacian at the working size: low = blurred or flat, high = crisp edges."""
    return float(cv2.Laplacian(_working(gray), cv2.CV_64F).var())


def brightness(gray: np.ndarray) -> dict[str, float]:
    work = _working(gray)
    p5, p95 = (float(v) for v in np.percentile(work, (5, 95)))
    return {"mean": round(float(work.mean()), 1), "p5": round(p5, 1), "p95": round(p95, 1), "contrast": round(p95 - p5, 1)}


def assess_page(
    image_bytes: bytes,
    *,
    text_native: bool = False,
    orientation: Optional[OrientationEstimate] = None,
    orientation_applied_cw: int = 0,
    skew: Optional[SkewEstimate] = None,
) -> dict:
    """Measurements and advisory flags for one page image, as a JSON-ready dict. Never raises: a page that cannot be measured gets
    {"error": ...}, and is still read."""
    try:
        pil = Image.open(io.BytesIO(image_bytes))
        dpi_info = pil.info.get("dpi")
        gray = np.array(pil.convert("L"))
        height, width = gray.shape[:2]
        long_edge = max(width, height)
        out: dict = {
            "width": width, "height": height, "long_edge_px": long_edge,
            "dpi_tag": round(float(dpi_info[0]), 1) if dpi_info else None,
            "est_dpi_if_a4": round(long_edge / A4_LONG_EDGE_INCHES, 1),
            "text_native": text_native,
        }
        if orientation is not None:
            out["orientation"] = {"detected_cw": orientation.rotate_cw, "confidence": round(orientation.confidence, 2),
                                  "method": orientation.method, "applied_cw": orientation_applied_cw}
        flags: list[str] = []
        if orientation_applied_cw:
            flags.append("rotated_to_upright")
        elif orientation is not None and orientation.rotate_cw and orientation.confidence < config.ORIENTATION_MIN_CONFIDENCE:
            flags.append("orientation_uncertain")
        if not text_native:
            out["sharpness"] = round(sharpness(gray), 1)
            out["brightness"] = brightness(gray)
            est = skew if skew is not None else estimate_skew_angle(gray)
            out["skew"] = {"angle": round(est.angle, 2), "method": est.method}
            if out["sharpness"] < config.QUALITY_SHARPNESS_MIN:
                flags.append("possibly_blurry")
            if out["est_dpi_if_a4"] < config.QUALITY_MIN_EST_DPI:
                flags.append("low_resolution")
            if out["brightness"]["mean"] < config.QUALITY_BRIGHTNESS_MIN:
                flags.append("dark")
            if out["brightness"]["contrast"] < config.QUALITY_CONTRAST_MIN:
                flags.append("low_contrast")
            if abs(est.angle) > config.QUALITY_SKEW_FLAG_DEG:
                flags.append("skewed")
        out["flags"] = flags
        return out
    except Exception as exc:  # noqa: BLE001 - a measurement must never stop a page being read
        return {"error": f"{type(exc).__name__}: {exc}", "flags": []}
