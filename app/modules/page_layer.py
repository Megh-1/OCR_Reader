"""
The page word layer: every word on the page with its position, grouped into lines, line segments and column blocks, plus the page's
ruling lines (cell borders). One structure for the template scan (app/modules/box_assign.py) to work on.

Coordinates are fractions of the upright, processed page - the same space a template's boxes are mapped into by the alignment:

* words - a digital page's own text layer (visible text only: invisible OCR text in render mode 3 is excluded by ingestion, as before), else
  the page's one cached Tesseract read (locate.page_words_with_confidence, shared with field grounding and the review evidence), without
  words that hold no letter or digit or fall under OCR_MIN_WORD_CONF;
* lines - group_lines from field_extraction (vertical centres within half a word height), each left to right;
* segments - a line split where the gap between two words is wider than SEGMENT_GAP_CHARS average character widths: the runs of one cell;
* blocks - segments stacked in one column: each lies at most BLOCK_MAX_GAP_LINES line heights below the previous one and overlaps it
  horizontally by at least half the narrower of the two;
* rulings - long horizontal and vertical strokes found on the image with OpenCV (morphological opening with a long kernel), and the PDF's
  own drawn lines when there is a text layer (TextLayer.rulings).

Nothing here decides which field a word belongs to; that is box_assign's job.
"""

from __future__ import annotations

import io
import statistics
from dataclasses import dataclass, field as dc_field
from typing import Optional, Sequence

import cv2
import numpy as np
from PIL import Image

from app.models.text_layer import TextLayer
from app.modules import locate
from app.modules.field_extraction import group_lines

Box = tuple[float, float, float, float]

TEXT_LAYER_CONFIDENCE = 100.0
SEGMENT_GAP_CHARS = 3.0  # a gap wider than this many average character widths ends a run of words
BLOCK_MAX_GAP_LINES = 1.5  # how far below the previous segment the next one of a block may start (line heights)
BLOCK_MIN_OVERLAP = 0.5  # horizontal overlap of two stacked segments, as a share of the narrower one
RULING_MIN_LENGTH = 0.02  # a stroke shorter than this (page fraction) is not a cell border
RULING_KERNEL_FRACTION = 1 / 40
OCR_MIN_WORD_CONF = 40.0  # a Tesseract word below this confidence is left out of an OCR page's layer: ruling debris and misreads  # the opening kernel is this share of the page's width (horizontal) or height (vertical)


@dataclass(frozen=True)
class PageWord:
    text: str
    box: Box
    conf: float


@dataclass
class PageLayer:
    words: list[PageWord]
    source: str  # "text_layer" | "ocr"
    lines: list[list[int]] = dc_field(default_factory=list)  # word indexes, top to bottom, each left to right
    segments: list[list[int]] = dc_field(default_factory=list)  # word indexes, in the order of their lines
    blocks: list[list[int]] = dc_field(default_factory=list)  # segment indexes, top to bottom
    rulings_h: list[tuple[float, float, float]] = dc_field(default_factory=list)  # (x0, y, x1)
    rulings_v: list[tuple[float, float, float]] = dc_field(default_factory=list)  # (x, y0, y1)
    char_width: float = 0.0  # median character width (page fraction)
    line_height: float = 0.0  # median word height (page fraction)
    line_of: dict[int, int] = dc_field(default_factory=dict)
    segment_of: dict[int, int] = dc_field(default_factory=dict)
    block_of: dict[int, int] = dc_field(default_factory=dict)  # segment -> block

    # ------------------------------------------------------------------ rulings

    def vertical_between(self, x_from: float, x_to: float, y: float) -> Optional[float]:
        """The x of a vertical ruling crossed going from x_from to x_to at height y (None when there is none)."""
        lo, hi = min(x_from, x_to), max(x_from, x_to)
        hits = [x for x, y0, y1 in self.rulings_v if lo < x < hi and y0 <= y <= y1]
        return (min(hits) if x_to > x_from else max(hits)) if hits else None

    def horizontal_between(self, y_from: float, y_to: float, x: float) -> Optional[float]:
        """The y of a horizontal ruling crossed going from y_from to y_to at x (None when there is none)."""
        lo, hi = min(y_from, y_to), max(y_from, y_to)
        hits = [y for x0, y, x1 in self.rulings_h if lo < y < hi and x0 <= x <= x1]
        return (min(hits) if y_to > y_from else max(hits)) if hits else None

    def cell_around(self, box: Box) -> Optional[Box]:
        """The ruled rectangle that encloses `box`: the nearest ruling on each side that spans the box's middle. None unless all four
        sides are ruled."""
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        left = [x for x, y0, y1 in self.rulings_v if x <= box[0] + 0.005 and y0 <= cy <= y1]
        right = [x for x, y0, y1 in self.rulings_v if x >= box[2] - 0.005 and y0 <= cy <= y1]
        top = [y for x0, y, x1 in self.rulings_h if y <= box[1] + 0.005 and x0 <= cx <= x1]
        bottom = [y for x0, y, x1 in self.rulings_h if y >= box[3] - 0.005 and x0 <= cx <= x1]
        if not (left and right and top and bottom):
            return None
        return (max(left), max(top), min(right), min(bottom))


def _char_width(words: Sequence[PageWord]) -> float:
    widths = [(w.box[2] - w.box[0]) / len(w.text) for w in words if len(w.text) >= 2]
    return statistics.median(widths) if widths else 0.01


def _overlap_share(a: Box, b: Box) -> float:
    inter = min(a[2], b[2]) - max(a[0], b[0])
    narrower = min(a[2] - a[0], b[2] - b[0])
    return inter / narrower if narrower > 0 and inter > 0 else 0.0


def _span(words: Sequence[PageWord], idx: Sequence[int]) -> Box:
    return (min(words[i].box[0] for i in idx), min(words[i].box[1] for i in idx), max(words[i].box[2] for i in idx), max(words[i].box[3] for i in idx))


def structure(layer: PageLayer) -> PageLayer:
    """Fills lines, segments and blocks of `layer` from its words."""
    words = layer.words
    layer.char_width = _char_width(words)
    heights = [w.box[3] - w.box[1] for w in words]
    layer.line_height = statistics.median(heights) if heights else 0.0
    layer.lines = group_lines(list(range(len(words))), box=lambda i: words[i].box)
    layer.segments, layer.line_of, layer.segment_of = [], {}, {}
    gap = SEGMENT_GAP_CHARS * layer.char_width
    for li, line in enumerate(layer.lines):
        current: list[int] = []
        for i in line:
            layer.line_of[i] = li
            if current and words[i].box[0] - words[current[-1]].box[2] > gap:
                layer.segments.append(current)
                current = []
            current.append(i)
        if current:
            layer.segments.append(current)
    for si, seg in enumerate(layer.segments):
        for i in seg:
            layer.segment_of[i] = si
    # blocks: each segment joins the block whose last segment sits directly above it in the same column
    layer.blocks, layer.block_of = [], {}
    for si, seg in enumerate(layer.segments):
        box = _span(words, seg)
        best = None
        for bi, block in enumerate(layer.blocks):
            last = _span(words, layer.segments[block[-1]])
            gap_y = box[1] - last[3]
            if -0.25 * layer.line_height < gap_y <= BLOCK_MAX_GAP_LINES * max(layer.line_height, last[3] - last[1]) and _overlap_share(box, last) >= BLOCK_MIN_OVERLAP:
                if best is None or gap_y < best[0]:
                    best = (gap_y, bi)
        if best is None:
            layer.blocks.append([si])
            layer.block_of[si] = len(layer.blocks) - 1
        else:
            layer.blocks[best[1]].append(si)
            layer.block_of[si] = best[1]
    return layer


def detect_rulings(image_bytes: bytes) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Long horizontal and vertical strokes on the page image: ([(x0, y, x1)], [(x, y0, y1)]) in page fractions."""
    gray = np.array(Image.open(io.BytesIO(image_bytes)).convert("L"))
    height, width = gray.shape
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    out_h, out_v = [], []
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, int(width * RULING_KERNEL_FRACTION)), 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, int(height * RULING_KERNEL_FRACTION))))
    for kernel, out, horizontal in ((h_kernel, out_h, True), (v_kernel, out_v, False)):
        lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
        contours, _ = cv2.findContours(lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            x, y, w, h = cv2.boundingRect(c)
            if horizontal and w / width >= RULING_MIN_LENGTH:
                out.append((x / width, (y + h / 2) / height, (x + w) / width))
            elif not horizontal and h / height >= RULING_MIN_LENGTH:
                out.append(((x + w / 2) / width, y / height, (y + h) / height))
    return out_h, out_v


def build(image_bytes: Optional[bytes], text_layer: Optional[TextLayer], *, image_rulings: bool = True) -> PageLayer:
    """The page word layer of one upright, processed page. `image_bytes` is the rendering the words are positioned on (the field image);
    `text_layer` the page's own text, when it has visible text."""
    if text_layer is not None:
        words = [PageWord(w.text, tuple(w.bbox), TEXT_LAYER_CONFIDENCE) for w in text_layer.words if w.text.strip()]
        layer = PageLayer(words=words, source="text_layer")
        for kind, x0, y0, x1, y1 in getattr(text_layer, "rulings", ()):
            (layer.rulings_h.append((x0, y0, x1)) if kind == "h" else layer.rulings_v.append((x0, y0, y1)))
    else:
        found = locate.page_words_with_confidence(image_bytes) if image_bytes is not None else ()
        # Only words with a letter or digit and a usable confidence: a page-wide read turns cell borders into "|", "_" and the like.
        layer = PageLayer(words=[PageWord(t, tuple(b), c) for t, b, c in found if any(ch.isalnum() for ch in t) and c >= OCR_MIN_WORD_CONF],
                          source="ocr")
    if image_rulings and image_bytes is not None:
        h, v = detect_rulings(image_bytes)
        layer.rulings_h.extend(h)
        layer.rulings_v.extend(v)
    return structure(layer)
