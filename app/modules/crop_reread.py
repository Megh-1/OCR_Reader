"""CROP_REREAD (V14 Day 3): one targeted reread of a field's own cell by the primary page engine.

When the page engines disagree on a field, or the primary's value is not on the page, and the matched template places the field reliably
(anchors found, alignment fitted, the field assigned and not contested), the field's cell - with its heading and the cell's ruling - is cut
from the full-resolution page image (enlarged when small) and read once more by the same model that read the page. That read is correlated
with the primary's, so it is never a vote: page_tiers keeps it only where the primary's value is not supported and the reread's is (the
field's rule, grounded, associated), and a kept value always goes to review (crop_reread). Without reliable alignment the field takes its
normal review. The value is kept as read: no normalising, so punctuation, leading zeros and decimals survive.
"""

from __future__ import annotations

import io
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PIL import Image

from app import config
from app.modules import page_reader
from app.modules.page_layer import Box

log = logging.getLogger(__name__)

HEADING_REACH = 0.08  # a heading of the field this far above or left of its box (page fraction) is cut with it
CELL_MARGIN = 0.012  # each side of the cell, so the ruling around it is in the crop (page fraction)
MIN_LONG_EDGE_PX = 1000  # a smaller crop is enlarged to this long edge ...
MAX_UPSCALE = 3.0  # ... by at most this factor
MAX_ATTEMPTS = 1  # one extra read per field: a failed call is not retried
# The engine did not answer at all: the page's later rereads are not sent, as each would wait out the same timeout inside one batch job
ENGINE_DOWN = frozenset({"timeout", "transport"})


@dataclass(frozen=True)
class Reread:
    """One reread of one field. `value` is None when the read failed or no crop could be cut."""

    field_id: str
    trigger: str  # "disagreement" | "ungrounded"
    value: str | None
    attempts: tuple[str, ...]  # the client's attempt outcomes ("ok", "timeout", ...), empty when no call was made
    seconds: float
    crop_px: tuple[int, int] = (0, 0)  # the size sent, after enlarging

    @property
    def ok(self) -> bool:
        return self.value is not None


def crop_box(box: Box, heading_boxes: Sequence[Box] = ()) -> Box | None:
    """The page-fraction box cut for a field: its box joined with each of its headings close above or left of it, padded by CELL_MARGIN and
    clipped to the page. None when nothing of it is on the page."""
    x0, y0, x1, y1 = box
    for hx0, hy0, hx1, hy1 in heading_boxes:
        above = hy1 <= y0 + 0.01 and y0 - hy1 <= HEADING_REACH and hx1 > x0 - HEADING_REACH and hx0 < x1
        left = hx1 <= x0 + 0.01 and x0 - hx1 <= HEADING_REACH and hy1 > y0 and hy0 < y1
        if above or left:
            x0, y0, x1, y1 = min(x0, hx0), min(y0, hy0), max(x1, hx1), max(y1, hy1)
    x0, y0, x1, y1 = max(0.0, x0 - CELL_MARGIN), max(0.0, y0 - CELL_MARGIN), min(1.0, x1 + CELL_MARGIN), min(1.0, y1 + CELL_MARGIN)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def cut(png: bytes, box: Box) -> bytes:
    """The box of the image as PNG, enlarged (LANCZOS) to MIN_LONG_EDGE_PX when smaller, by at most MAX_UPSCALE."""
    img = Image.open(io.BytesIO(png)).convert("RGB")
    rect = (round(box[0] * img.width), round(box[1] * img.height), round(box[2] * img.width), round(box[3] * img.height))
    part = img.crop(rect)
    long_edge = max(part.size)
    if 0 < long_edge < MIN_LONG_EDGE_PX:
        scale = min(MAX_UPSCALE, MIN_LONG_EDGE_PX / long_edge)
        part = part.resize((max(1, round(part.width * scale)), max(1, round(part.height * scale))), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    part.save(out, "PNG")
    return out.getvalue()


RereadFn = Callable[[str, str, Box, Sequence[Box]], Reread]


def reader(png: bytes, spec, fields: page_reader.ReaderFields, transport=None) -> RereadFn:
    """The reread page_tiers calls: (field id, trigger, the field's box, its heading boxes) -> Reread. `png` is the image the boxes are on.
    One per page: once the engine stops answering, every later field is a failed reread with no call."""
    # Ask in the wording of the engine's page read (page_pipeline.read_pages)
    skeleton = spec.prompt_style == "skeleton"
    down = False

    def read(fid: str, trigger: str, box: Box, headings: Sequence[Box]) -> Reread:
        nonlocal down
        t0 = time.time()
        area = crop_box(box, headings)
        if area is None or down:
            return Reread(fid, trigger, None, (), 0.0)
        try:
            image = cut(png, area)
        except (OSError, ValueError):  # an image PIL cannot open or cut is this field's failed reread, never the page's
            return Reread(fid, trigger, None, ("decode_failure",), round(time.time() - t0, 2))
        try:
            size = Image.open(io.BytesIO(image)).size
            got = page_reader.read_page(image, spec, only=[fid], reader=fields, transport=transport, normalise=False, max_attempts=MAX_ATTEMPTS,
                                        skeleton=skeleton, sharper=config.READER_PAGE_SHARPER and not skeleton)
        except Exception as exc:  # noqa: BLE001 - an extra read must never cost the page its normal result
            log.warning("crop reread failed (%s)", type(exc).__name__)
            return Reread(fid, trigger, None, ("other_error",), round(time.time() - t0, 2))
        down = bool(got.attempt_log) and got.attempt_log[-1] in ENGINE_DOWN
        value = got.fields[fid].value if got.ok and fid in got.fields else None
        return Reread(fid, trigger, value, tuple(got.attempt_log), round(time.time() - t0, 2), size)

    return read
