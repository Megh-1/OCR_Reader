"""Fail-open routing for multipage AWB packets. Never changes a page's template match."""
from __future__ import annotations

import io
import logging
import re
from collections import defaultdict
from time import perf_counter

import pytesseract
from PIL import Image

from app.models.text_layer import TextLayer
from app.schemas.page_routing import PageRoute

log = logging.getLogger(__name__)

# A standalone document title must be visible near the top, with corroboration
# elsewhere on the page. A keyword in a field, stamp or attached reference is insufficient.
ATTACHMENTS = {
    "invoice": (("commercial invoice", "tax invoice", "pro forma invoice"),
                ("invoice number", "invoice date", "unit price", "taxable value", "subtotal")),
    "packing_list": (("packing list", "packing slip"),
                     ("package number", "carton number", "total packages", "packing details", "net weight")),
    "customs_declaration": (("shipping bill", "export declaration", "customs declaration"),
                           ("customs house", "port code", "shipping bill number", "assessable value", "exporter")),
    "cover_sheet": (("cover sheet", "cover page", "fax cover sheet", "document checklist"),
                    ("enclosures", "pages enclosed", "documents enclosed", "fax number", "cover sheet only")),
    "delivery_note": (("delivery note", "delivery challan", "proof of delivery"),
                      ("delivery date", "received by", "delivered by", "delivery address")),
}
AWB_TITLES = ("air waybill", "air way bill", "air consignment note", "airway bill")
AWB_FORM_CUES = ("not negotiable", "airport of departure", "airport of destination", "by first carrier",
                 "declared value for carriage", "chargeable weight", "nature and quantity of goods",
                 "shipper s name and address", "consignee s name and address")
CONTINUATION_CUES = ("continuation", "continued", "attached sheet", "nature of goods",
                     "nature and quantity", "goods description", "description of goods")
# Matched on _norm text, so hyphens are spaces. The form prints 157-1234 5675, or 157 DEL 12345675 in its corner.
AWB_REFERENCE = re.compile(r"\b(?:awb|hawb|mawb|waybill)\b|\b\d{3} ?(?:[a-z]{3} ?)?\d{4} ?\d{4}\b")


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _contains(text: str, cue: str) -> bool:
    return f" {cue} " in f" {text} "


def _ocr_lines(image_bytes: bytes) -> list[tuple[str, float, float]]:
    with Image.open(io.BytesIO(image_bytes)) as image:
        gray = image.convert("L")
    if gray.getextrema()[0] >= 245:
        return [("", 0, 100)]
    gray.thumbnail((1450, 1850), Image.Resampling.LANCZOS)
    data = pytesseract.image_to_data(gray, config="--psm 11", output_type=pytesseract.Output.DICT, timeout=12)
    lines = defaultdict(list)
    for i, text in enumerate(data["text"]):
        if text.strip():
            key = tuple(data[k][i] for k in ("block_num", "par_num", "line_num"))
            lines[key].append((text, data["top"][i] / gray.height, float(data["conf"][i])))
    return [(" ".join(w[0] for w in line), min(w[1] for w in line), min(w[2] for w in line))
            for line in lines.values()]


def _native_lines(layer: TextLayer) -> list[tuple[str, float, float]]:
    rows: list[list] = []
    for word in sorted(layer.words, key=lambda w: (w.bbox[1] + w.bbox[3]) / 2):
        y = (word.bbox[1] + word.bbox[3]) / 2
        if not rows or abs(y - rows[-1][0]) > .006:
            rows.append([y, []])
        rows[-1][1].append(word)
    return [(" ".join(w.text for w in sorted(words, key=lambda w: w.bbox[0])), y, 100) for y, words in rows]


def classify(lines: list[tuple[str, float, float]]) -> PageRoute:
    if lines == [("", 0, 100)]:
        return PageRoute(classification="attachment", reason="blank_page", state="extracting", skip_candidate=True)
    all_text = _norm(" ".join(text for text, _, _ in lines))
    header = [_norm(text) for text, y, conf in lines if y <= .28 and conf >= 70]
    form_cues = sum(_contains(all_text, cue) for cue in AWB_FORM_CUES)
    awb_title = any(_contains(line, title) for line in header for title in AWB_TITLES)
    if (awb_title and form_cues) or form_cues >= 3:
        return PageRoute(classification="awb", reason="awb_form", state="extracting")
    if any(_contains(all_text, cue) for cue in CONTINUATION_CUES):
        return PageRoute(classification="continuation", reason="possible_continuation", state="extracting")
    if form_cues or AWB_REFERENCE.search(all_text) or any(_contains(all_text, t) for t in AWB_TITLES):
        return PageRoute(classification="uncertain", reason="possible_awb", state="extracting")
    for reason, (titles, signals) in ATTACHMENTS.items():
        if any(line in titles for line in header) and sum(_contains(all_text, s) for s in signals) >= 2:
            return PageRoute(classification="attachment", reason=reason, state="extracting", skip_candidate=True)
    return PageRoute(classification="uncertain", reason="insufficient_evidence", state="extracting")


def plan(pages: list[bytes], layers: list[TextLayer | None], *, allow_skips: bool) -> tuple[list[PageRoute], float]:
    start = perf_counter()
    proposals = []
    for index, (page, layer) in enumerate(zip(pages, layers, strict=True)):
        try:
            proposal = classify(_native_lines(layer) if layer is not None else _ocr_lines(page))
        except Exception as exc:  # OCR is an optimization. The regular reader still gets the page.
            log.warning("Page routing could not read page %d (%s)", index + 1, type(exc).__name__)
            proposal = PageRoute(classification="uncertain", reason="routing_read_failed", state="extracting")
        # A partial PDF text layer can hide raster content. Require a raster
        # reading that independently proposes the same attachment before skipping.
        if layer is not None and proposal.skip_candidate:
            try:
                raster = classify(_ocr_lines(page))
                if not raster.skip_candidate or proposal.reason != raster.reason:
                    proposal = raster if raster.classification in ("awb", "continuation") else PageRoute(
                        classification="uncertain", reason="text_and_image_disagree", state="extracting")
            except Exception as exc:
                log.warning("Page routing could not confirm attachment on page %d (%s)", index + 1, type(exc).__name__)
                proposal = PageRoute(classification="uncertain", reason="routing_read_failed", state="extracting")
        proposals.append(proposal)
    has_awb = any(p.classification == "awb" for p in proposals)
    for p in proposals:
        if p.skip_candidate and not has_awb:
            p.skip_candidate = False
            p.reason = "no_awb_in_packet"
        if allow_skips and p.skip_candidate:
            p.state = "skipped"
    return proposals, round(perf_counter() - start, 3)
