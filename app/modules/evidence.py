"""
What a reviewer may be shown as evidence for one field of one stored result, and whether that evidence is good enough to accept the value
together with others. Display and review-eligibility only: it never changes a tier, a validation or a score.

Two kinds of evidence, in the coordinate system of the stored review image (the upright, processed page):

* template boxes - the boxes the template path read, recorded on the result when a template matched the page (page_meta["field_boxes"],
  already moved by that page's alignment). A page no template matched has none, and the template's default positions are never used instead.
* located words - the value's source text found among the page's OCR words (locate.py). Found in one place: that place. Found in several,
  or not at all: the location is uncertain and the whole page is shown.

Page words are read with Tesseract once per page and kept in extraction_results.page_words, keyed by the image's MD5 and WORDS_VERSION, so
a changed image or a changed locator reads them again.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Iterable, Optional

from sqlalchemy import func, select, update

from app.models.extraction_result import ExtractionResultRecord
from app.modules import locate

log = logging.getLogger(__name__)

WORDS_VERSION = "1"  # bump when page_words changes what it reads: every stored record is then read again
CELL_SLACK = 0.02  # a located word just outside a field's box (page fraction) still belongs to it
RELIABLE = frozenset({"template", "located"})


def _key(md5_hex: str) -> str:
    return f"{md5_hex}:{WORDS_VERSION}"


def words_record(image_bytes: bytes, words=None) -> Optional[dict]:
    """The page's words as stored with a result, or None when Tesseract could not read the page (nothing is cached then). `words` already read
    from the same page (in page fractions, so any rendering of it) are stored as they are."""
    if words is None:
        try:
            words = locate.page_words(image_bytes)
        except Exception:  # noqa: BLE001 - evidence is optional; a result is never lost over it
            log.exception("could not read the page's words for the review evidence")
            return None
    return {"key": _key(hashlib.md5(image_bytes).hexdigest()), "words": [[text, *box] for text, box in words]}


def _words(session, result_id: int, stored: Optional[dict], md5_hex: str):
    """The page's words, from the stored record when it still belongs to this image, else read now and stored."""
    if not stored or stored.get("key") != _key(md5_hex):
        image = session.scalar(select(ExtractionResultRecord.page_image).where(ExtractionResultRecord.id == result_id))
        stored = words_record(image)
        if stored is None:
            return None
        session.execute(update(ExtractionResultRecord).where(ExtractionResultRecord.id == result_id).values(page_words=stored))
        session.commit()
    return tuple((w[0], tuple(w[1:5])) for w in stored["words"])


def _sane(box) -> bool:
    return bool(box) and len(box) == 4 and 0 <= box[0] < box[2] <= 1.001 and 0 <= box[1] < box[3] <= 1.001


def _inside(match: list[list[float]], box: list[float]) -> bool:
    cx = (min(b[0] for b in match) + max(b[2] for b in match)) / 2
    cy = (min(b[1] for b in match) + max(b[3] for b in match)) / 2
    return box[0] - CELL_SLACK <= cx <= box[2] + CELL_SLACK and box[1] - CELL_SLACK <= cy <= box[3] + CELL_SLACK


def _outcome(status: str, text: str = "", boxes=(), candidates=()) -> dict:
    return {"status": status, "reliable": status in RELIABLE, "text": text, "boxes": list(boxes), "candidates": list(candidates)}


def decide(field: dict, box: Optional[list], words) -> dict:
    """Evidence for one stored field. `box` is its recorded template box (None on a page no template matched); `words` a callable giving the
    page's words (None when they cannot be read), only called when the box alone does not settle it."""
    text = (field.get("source_text") or field.get("value") or "").strip()
    box = list(box) if _sane(box) else None
    if box and not field.get("engines"):  # read by the template path from this very box
        return _outcome("template", text, [box])
    if not text:  # nothing was read, so there is nothing to look for
        return _outcome("template", text, [box]) if box else _outcome("blank", text)
    page = words()
    if page is None:
        return _outcome("unavailable", text, candidates=[[box]] if box else [])
    matches = locate.find_matches(page, text)
    if box:
        # A page engine read this value from the whole page. The field's cell is the evidence unless the value is only printed elsewhere.
        if matches and not any(_inside(m, box) for m in matches):
            return _outcome("elsewhere", text, candidates=matches)
        return _outcome("template", text, [box])
    if len(matches) == 1:
        return _outcome("located", text, matches[0])
    return _outcome("ambiguous", text, candidates=matches) if matches else _outcome("not_found", text)


def with_region(outcome: dict, region: Optional[dict], field: dict) -> dict:
    """The template scan's region on top of the evidence: where the box was read from its box, the highlight is the region it grew to, with
    the drawn box and box_assign's flags beside it for the reviewer (overflow shaded, "contested"). And how the value was tied to its field."""
    if region and region.get("grown_box") and outcome["status"] == "template" and _sane(region["grown_box"]):
        outcome = {**outcome, "boxes": [list(region["grown_box"])], "drawn_box": list(region.get("drawn_box") or []), "flags": list(region.get("flags") or [])}
    elif region:
        outcome = {**outcome, "flags": list(region.get("flags") or [])}
    source = (field.get("association") or {}).get("source") if field.get("field_associated") else None
    return {**outcome, "association_source": source}


def evidence_for(session, pairs: Iterable[tuple[int, str]]) -> dict[tuple[int, str], dict]:
    """(result id, field id) -> evidence. Each result's row and words are loaded once, whatever the number of its fields."""
    by_result: dict[int, set[str]] = {}
    for result_id, field_id in pairs:
        by_result.setdefault(result_id, set()).add(field_id)
    out: dict[tuple[int, str], dict] = {}
    if not by_result:
        return out
    rows = session.execute(
        select(
            ExtractionResultRecord.id, ExtractionResultRecord.template_matched, ExtractionResultRecord.fields, ExtractionResultRecord.page_meta,
            ExtractionResultRecord.page_words, func.md5(ExtractionResultRecord.page_image).label("md5"),
        ).where(ExtractionResultRecord.id.in_(list(by_result)))
    ).all()
    for row in rows:
        cache: list = []

        def words(row=row, cache=cache):
            if not cache:
                cache.append(_words(session, row.id, row.page_words, row.md5))
            return cache[0]

        boxes = (row.page_meta or {}).get("field_boxes") if row.template_matched else None
        regions = ((row.page_meta or {}).get("template_scan") or {}) if row.template_matched else {}
        for field_id in by_result[row.id]:
            field = (row.fields or {}).get(field_id)
            if field is None or row.md5 is None:
                out[(row.id, field_id)] = _outcome("no_image" if field is not None else "missing")
            else:
                out[(row.id, field_id)] = with_region(decide(field, (boxes or {}).get(field_id), words), regions.get(field_id), field)
    for result_id, field_ids in by_result.items():
        for field_id in field_ids:
            out.setdefault((result_id, field_id), _outcome("missing"))
    return out
