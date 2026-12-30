"""
What happens to a raster page BEFORE the template path and the page-first path branch (called once from pipeline.process_page):

  1. orientation: a page Tesseract's OSD is confident is turned by 90/180/270 degrees is turned upright (preprocessing.correct_orientation).
     A page with a text layer is never touched. The upright page is what BOTH paths read and what the stored review image is made from, so the
     page the reviewer sees, the page the template boxes address and the page the highlight is located on share one coordinate system.
  2. measurements: sharpness, brightness, resolution, skew, orientation (page_quality.assess_page): stored, flagged for a person, never used to decide.
  3. the image the page engines are shown: the upright page as it is ("raw", the default) or the same page after
     preprocessing.preprocess_for_vlm ("preprocessed"), chosen by config.READER_VLM_INPUT. Every page engine gets the same bytes.

The original page (as ingested) is kept untouched in `original_bytes`. Nothing here changes grounding, the AWB rules, agreement or auto-approval: a
page that cannot be measured or corrected is simply read as it came.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from typing import Optional

import numpy as np
from PIL import Image

from app import config
from app.modules import page_quality
from app.modules.preprocessing import (
    OrientationEstimate,
    OrientedPage,
    SkewEstimate,
    VlmInput,
    correct_orientation,
    estimate_skew_angle,
    preprocess_for_vlm,
)

log = logging.getLogger(__name__)

VLM_INPUT_MODES = ("raw", "preprocessed")


@dataclass
class PagePrep:
    original_bytes: bytes  # the page as ingested; never modified
    image_bytes: bytes  # the upright page every path reads (the SAME object as original_bytes when no turn was applied)
    text_native: bool
    orientation: OrientedPage
    quality: dict
    skew: Optional[SkewEstimate] = None

    @property
    def turned_cw(self) -> int:
        return self.orientation.applied_cw


def vlm_input_mode() -> str:
    mode = (config.READER_VLM_INPUT or "raw").strip().lower()
    if mode not in VLM_INPUT_MODES:
        log.warning("READER_VLM_INPUT=%r is not one of %s; using raw", config.READER_VLM_INPUT, VLM_INPUT_MODES)
        return "raw"
    return mode


def prepare_page(page_bytes: bytes, text_layer, *, anchor_turn: Optional[int] = None) -> PagePrep:
    """Orientation fix and measurements for one page. Never raises: whatever fails leaves the page as it came."""
    text_native = text_layer is not None
    unchanged = OrientedPage(page_bytes, OrientationEstimate(0, 0.0, "skipped"), 0)
    prep = PagePrep(original_bytes=page_bytes, image_bytes=page_bytes, text_native=text_native, orientation=unchanged, quality={"flags": []})
    try:
        if not text_native and config.ORIENTATION_CORRECTION:
            if anchor_turn is None:
                prep.orientation = correct_orientation(page_bytes, config.ORIENTATION_MIN_CONFIDENCE)
            else:
                prep.orientation = correct_orientation(page_bytes, 0, OrientationEstimate(anchor_turn, 0, "anchors"))
            prep.image_bytes = prep.orientation.image_bytes
        if not text_native:
            prep.skew = estimate_skew_angle(np.array(Image.open(io.BytesIO(prep.image_bytes)).convert("L")))
        prep.quality = page_quality.assess_page(
            prep.image_bytes,
            text_native=text_native,
            orientation=prep.orientation.estimate if prep.orientation.estimate.method != "skipped" else None,
            orientation_applied_cw=prep.orientation.applied_cw,
            skew=prep.skew,
        )
    except Exception:  # noqa: BLE001 - measuring or turning a page must never stop it being read
        log.exception("page preparation failed; the page is read as it came")
        prep.image_bytes = page_bytes
        prep.orientation = unchanged
        prep.quality = {"error": "page preparation failed", "flags": []}
    return prep


def vlm_image(prep: PagePrep) -> tuple[bytes, dict]:
    """The bytes the page engines are shown, and a record of how they were made. Falls back to the upright page if the profile fails."""
    mode = vlm_input_mode()
    info: dict = {"mode": mode, "applied": [], "skipped": None}
    if mode == "raw":
        return prep.image_bytes, info
    try:
        v: VlmInput = preprocess_for_vlm(prep.image_bytes, text_native=prep.text_native, skew=prep.skew)
    except Exception:  # noqa: BLE001
        log.exception("VLM preprocessing failed; the engines are shown the upright page as it is")
        return prep.image_bytes, {**info, "error": "preprocess_for_vlm failed"}
    info.update(
        applied=v.applied, skipped=v.skipped, skew_angle_applied=round(v.skew_angle_applied, 2), document_detected=v.document_detected,
        size=list(v.final_size), changed=v.image_bytes is not prep.image_bytes,
    )
    return v.image_bytes, info


def page_meta(prep: PagePrep, vlm_info: Optional[dict], read_by_page_engines: bool) -> dict:
    """The JSON stored with the result (extraction_results.page_meta)."""
    o = prep.orientation
    return {
        "quality": prep.quality,
        "orientation": {"detected_cw": o.estimate.rotate_cw, "confidence": round(o.estimate.confidence, 2), "method": o.estimate.method, "applied_cw": o.applied_cw},
        "vlm_input": {**(vlm_info or {"mode": vlm_input_mode()}), "used": read_by_page_engines},
    }
