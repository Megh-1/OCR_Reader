"""
The review evidence (app/modules/evidence.py): which box, if any, a reviewer is shown for a stored value, and that a value without reliable
evidence cannot be accepted or corrected together with others. Page readers and template identification are mocked; the pages are synthetic.
"""

import io
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest
import pytesseract
from PIL import Image, ImageDraw

import app.modules.locate as locate_mod
import app.modules.pipeline as pipeline
from app import config
from app.db import SessionLocal
from app.models.extraction_result import ExtractionResultRecord
from app.models.review_queue import ReviewQueueRecord
from app.modules import evidence, page_pipeline, review_queue
from app.modules.alignment import Alignment
from app.modules.grounding import PageText
from app.modules.page_reader import FIELD_IDS, PageRead, ReadField
from app.modules.review_groups import BulkRefusedError, bulk_accept, bulk_correct
from app.modules.template_store import get_latest_template
from app.schemas.template import TemplateField
from scripts.seed_templates import AIR_WAYBILL, seed
from tests.page_fixtures import _font, skewed, to_png, turned_ccw
from tests.test_page_prep import SPECS, stub_osd

# ----- words as Tesseract would give them --------------------------------------------------------------------------------------------------------------

CELL = [0.55, 0.03, 0.80, 0.09]
AWB = ("176-12345675", (0.60, 0.05, 0.75, 0.07))
AGAIN = ("176-12345675", (0.10, 0.80, 0.25, 0.82))
NEIGHBOUR = ("176-12345676", (0.10, 0.50, 0.25, 0.52))
OTHER = ("SHIPPER", (0.05, 0.10, 0.12, 0.12))


def decide(value, words, box=None, engines=("page_a",)):
    return evidence.decide({"value": value, "source_text": value, "engines": list(engines)}, box, lambda: words)


def test_a_value_printed_once_is_located():
    out = decide(AWB[0], (OTHER, AWB))
    assert out["status"] == "located" and out["reliable"] and out["boxes"] == [list(AWB[1])]


def test_a_value_printed_twice_is_ambiguous_and_neither_is_picked():
    out = decide(AWB[0], (AWB, OTHER, AGAIN))
    assert out["status"] == "ambiguous" and not out["reliable"] and out["boxes"] == []
    assert sorted(out["candidates"]) == sorted([[list(AWB[1])], [list(AGAIN[1])]])


def test_a_number_one_digit_away_is_not_a_second_occurrence():
    out = decide(AWB[0], (AWB, NEIGHBOUR))
    assert out["status"] == "located" and out["boxes"] == [list(AWB[1])]


def test_a_value_that_is_not_on_the_page_is_not_located():
    out = decide("WAYNE INDUSTRIES GOTHAM", (OTHER, AWB))
    assert out["status"] == "not_found" and not out["reliable"] and out["boxes"] == [] and out["candidates"] == []


def test_the_field_box_of_a_matched_template_settles_which_occurrence():
    out = decide(AWB[0], (AGAIN, AWB), box=CELL)
    assert out["status"] == "template" and out["reliable"] and out["boxes"] == [CELL]


def test_a_value_printed_only_outside_its_field_box_is_not_evidenced_by_the_box():
    out = decide(AWB[0], (AGAIN,), box=CELL)
    assert out["status"] == "elsewhere" and not out["reliable"] and out["candidates"] == [[list(AGAIN[1])]]


def test_a_value_the_template_path_read_from_its_box_needs_no_search():
    def never():
        raise AssertionError("the page must not be read")

    out = evidence.decide({"value": "x"}, CELL, never)
    assert out["status"] == "template" and out["boxes"] == [CELL]


def test_an_unreadable_page_is_never_called_reliable():
    out = evidence.decide({"value": "x", "engines": ["page_a"]}, None, lambda: None)
    assert out["status"] == "unavailable" and not out["reliable"]


# ----- stored results: template-matched, template-free, caching ------------------------------------------------------------------------------------------


def stored(fields, *, matched, boxes=None, image=b"page", engines=("page_a",)):
    with SessionLocal() as session:
        row = ExtractionResultRecord(
            template_id=f"ev_{uuid.uuid4().hex}", template_version=1, template_matched=matched, extracted_at=datetime.now(timezone.utc), overall_status="needs_review",
            page_image=image, page_meta={"field_boxes": boxes} if boxes else None,
            fields={k: {"value": v, "source_text": v, "engines": list(engines), "confidence": 66.0, "needs_review": True, "approval_tier": "spot_check", "reasons": []} for k, v in fields.items()},
        )
        session.add(row)
        session.commit()
        return row.id


def look(result_id, field_id):
    with SessionLocal() as session:
        return evidence.evidence_for(session, [(result_id, field_id)])[(result_id, field_id)]


@pytest.fixture()
def words(monkeypatch):
    """What "Tesseract" reads on a stored page, by the page's bytes; counts the reads."""
    pages = {b"once": (OTHER, AWB), b"twice": (AWB, AGAIN), b"page": (OTHER, AWB), b"new": (AGAIN,)}
    reads = []
    monkeypatch.setattr(locate_mod, "page_words", lambda image: (reads.append(image), pages[image])[1])
    return reads


def test_a_page_no_template_matched_never_gets_template_boxes(words):
    rid = stored({"awb_number": "NOT ON THE PAGE"}, matched=False, boxes={"awb_number": CELL}, engines=())  # even if boxes were recorded
    out = look(rid, "awb_number")
    assert out["status"] == "not_found" and out["boxes"] == [] and out["candidates"] == []


def test_a_matched_result_from_before_boxes_were_recorded_is_located_not_cropped(words):
    rid = stored({"awb_number": AWB[0]}, matched=True, engines=())
    assert look(rid, "awb_number")["status"] == "located"


def test_the_page_is_read_once_however_often_it_is_looked_at(words):
    rid = stored({"awb_number": AWB[0], "carrier": "SHIPPER"}, matched=False, image=b"once")
    for _ in range(3):
        assert look(rid, "awb_number")["reliable"] and look(rid, "carrier")["reliable"]
    assert words == [b"once"]


def test_a_changed_image_or_locator_version_reads_the_page_again(words, monkeypatch):
    rid = stored({"awb_number": AWB[0]}, matched=False, image=b"once")
    assert look(rid, "awb_number")["boxes"] == [list(AWB[1])]
    with SessionLocal() as session:
        session.get(ExtractionResultRecord, rid).page_image = b"new"
        session.commit()
    assert look(rid, "awb_number")["boxes"] == [list(AGAIN[1])]
    monkeypatch.setattr(evidence, "WORDS_VERSION", "2")
    look(rid, "awb_number")
    assert words == [b"once", b"new", b"new"]


def test_a_failed_read_is_not_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(locate_mod, "page_words", lambda image: (calls.append(1), (_ for _ in ()).throw(RuntimeError("tesseract died")))[1])
    rid = stored({"awb_number": AWB[0]}, matched=False, image=uuid.uuid4().bytes)
    assert look(rid, "awb_number")["status"] == "unavailable" and look(rid, "awb_number")["status"] == "unavailable"
    assert len(calls) == 2


# ----- bulk approval ------------------------------------------------------------------------------------------------------------------------------------


def spot(result_id, field_id, value, reader=None, confidence=80.0):
    return review_queue.enqueue_spot_check(result_id, field_id, value, confidence, "no_validator", reader=reader)


def pending(entry_id) -> bool:
    with SessionLocal() as session:
        return session.get(ReviewQueueRecord, entry_id).status == "pending"


@pytest.fixture()
def clear_and_unclear(words):
    """The same value read on two documents: printed once on the first, twice on the second."""
    ids = [spot(stored({"awb_number": AWB[0]}, matched=False, image=image), "awb_number", AWB[0]) for image in (b"once", b"twice")]
    return ids


def test_bulk_accept_is_refused_whole_when_one_value_has_unclear_evidence(clear_and_unclear):
    clear, unclear = clear_and_unclear
    with pytest.raises(BulkRefusedError) as refused:
        bulk_accept(clear_and_unclear)
    assert refused.value.refused == {unclear: "evidence_ambiguous"}
    assert pending(clear) and pending(unclear)


def test_bulk_correct_is_refused_the_same_way(clear_and_unclear):
    with pytest.raises(BulkRefusedError) as refused:
        bulk_correct(clear_and_unclear, "176-11111110")
    assert set(refused.value.refused.values()) == {"evidence_ambiguous"} and all(pending(i) for i in clear_and_unclear)


def test_an_unclear_value_is_still_resolved_one_at_a_time(clear_and_unclear):
    review_queue.resolve_field_review(clear_and_unclear[1], AWB[0])
    assert not pending(clear_and_unclear[1])


def test_accept_agreed_leaves_values_without_reliable_evidence(client, words):
    from app.models.batch import BatchDocumentRecord, BatchRecord

    results = [stored({"awb_number": AWB[0]}, matched=False, image=image) for image in (b"once", b"twice", b"page")]
    ids = [spot(r, "awb_number", AWB[0], reader="vlm", confidence=config.VLM_GATED_CONFIDENCE) for r in results]
    batch_id = uuid.uuid4().hex
    with SessionLocal() as session:
        session.add(BatchRecord(id=batch_id, created_at=datetime.now(timezone.utc)))
        session.flush()
        session.add(BatchDocumentRecord(batch_id=batch_id, position=0, filename="a.pdf", status="completed", created_at=datetime.now(timezone.utc),
                                        result={"pages": [{"extraction_result_id": r} for r in results]}))
        session.commit()
    out = client.post("/review/accept-agreed", json={"batch_id": batch_id}).json()
    assert sorted(out["accepted"] + out["held_for_audit"]) == sorted([ids[0], ids[2]]) and pending(ids[1])


# ----- the grouped review tabs ---------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("by", ["field", "value", "document"])
def test_every_grouped_tab_carries_each_entrys_own_evidence(client, clear_and_unclear, by):
    template = stored_template_of(clear_and_unclear[0])
    other = stored_template_of(clear_and_unclear[1])
    with SessionLocal() as session:  # one group: the two documents are of one template
        row = session.get(ReviewQueueRecord, clear_and_unclear[1])
        session.get(ExtractionResultRecord, row.payload["extraction_result_id"]).template_id = template
        session.commit()
    assert other != template
    params = {"by": by, "include_rejected": "true"}
    if by != "document":
        params["template_id"] = template
    groups = client.get("/review/groups", params={**params, "limit": 200}).json()["groups"]
    entries = {e["id"]: (e, g) for g in groups for e in g["entries"] if e["id"] in clear_and_unclear}
    (clear, clear_group), (unclear, unclear_group) = (entries[i] for i in clear_and_unclear)
    assert clear["evidence"]["status"] == "located" and clear["bulk_ok"]
    assert unclear["evidence"]["status"] == "ambiguous" and not unclear["bulk_ok"]
    if by == "value":
        assert clear_group is unclear_group and clear_group["accept_ok"] is False
    elif by == "field":
        assert clear_group["needs_person"] == 1
    else:
        assert clear_group["needs_person"] == 0 and unclear_group["needs_person"] == 1


def stored_template_of(entry_id) -> str:
    with SessionLocal() as session:
        row = session.get(ReviewQueueRecord, entry_id)
        return session.get(ExtractionResultRecord, row.payload["extraction_result_id"]).template_id


# ----- the whole pipeline: which boxes are recorded, and in which coordinates ----------------------------------------------------------------------------

MARK = "ZEPHYRQUARTZ 48213"
MARK_AT = (0.60, 0.62)  # page fraction of the mark's left top corner


def marked_page(size=(1400, 1980)) -> Image.Image:
    """An upright page of unrepeated words with one mark at a known place."""
    img = Image.new("L", size, 255)
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(("Air cargo manifest sheet for the northern terminal", "Goods must be declared before loading begins today",
                              "Handlers check each pallet against the booking", "Carriers keep one signed copy at the counter")):
        draw.text((90, 120 + 70 * i), line, fill=0, font=_font(34))
    draw.text((MARK_AT[0] * size[0], MARK_AT[1] * size[1]), MARK, fill=0, font=_font(34))
    return img


def ink_under(result_id: int, box) -> str:
    """What Tesseract reads in `box` of the stored review image: the crop a reviewer would be shown."""
    with SessionLocal() as session:
        image = Image.open(io.BytesIO(session.get(ExtractionResultRecord, result_id).page_image))
    w, h = image.size
    crop = image.crop((int(box[0] * w) - 8, int(box[1] * h) - 8, int(box[2] * w) + 8, int(box[3] * h) + 8))
    return pytesseract.image_to_string(crop, config="--psm 7").upper()


def engines(monkeypatch):
    def fake(png, spec, **kw):
        fields = {fid: ReadField(value="", source_text="") for fid in FIELD_IDS}
        fields["nature_of_goods"] = ReadField(value=MARK, source_text=MARK)
        return PageRead(fields=fields, ok=True, reason=None, engine=spec.name)

    monkeypatch.setattr(page_pipeline.page_reader, "read_page", fake)


def identify(monkeypatch, template=None):
    found = (SimpleNamespace(confirmed=True, reason=None, template_id=template.template_id, version=template.version, alignment=None) if template
             else SimpleNamespace(confirmed=False, reason="no_match", template_id=None, version=None, alignment=None))
    monkeypatch.setattr(pipeline, "identify_document_type", lambda *a, **k: found)


@pytest.fixture()
def page_mode(monkeypatch):
    if get_latest_template("air_waybill") is None:
        seed([AIR_WAYBILL])
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr=MARK))
    engines(monkeypatch)


def meta_of(result_id) -> dict:
    with SessionLocal() as session:
        row = session.get(ExtractionResultRecord, result_id)
        return {"matched": row.template_matched, "boxes": (row.page_meta or {}).get("field_boxes"), "words": row.page_words,
                "size": Image.open(io.BytesIO(row.page_image)).size}


def test_a_template_free_page_records_no_boxes_and_keeps_its_words(page_mode, monkeypatch):
    identify(monkeypatch)
    stub_osd(monkeypatch, 0, 0.0)
    rid = pipeline.process_page(to_png(marked_page()), 0, None).extraction_result_id
    meta = meta_of(rid)
    assert meta["matched"] is False and meta["boxes"] is None and meta["words"]["words"]
    out = look(rid, "nature_of_goods")
    assert out["status"] == "located" and "ZEPHYRQUARTZ" in ink_under(rid, out["boxes"][0])


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_located_words_stay_on_the_value_when_the_scan_was_rotated(page_mode, monkeypatch, turn):
    identify(monkeypatch)
    stub_osd(monkeypatch, turn)
    rid = pipeline.process_page(to_png(turned_ccw(marked_page(), turn)), 0, None).extraction_result_id
    out = look(rid, "nature_of_goods")
    assert out["status"] == "located" and "ZEPHYRQUARTZ" in ink_under(rid, out["boxes"][0])
    assert out["boxes"][0][0] == pytest.approx(MARK_AT[0], abs=0.02) and out["boxes"][0][1] == pytest.approx(MARK_AT[1], abs=0.02)


@pytest.mark.parametrize("mode", ["raw", "preprocessed"])
def test_the_vlm_input_mode_does_not_move_the_evidence(page_mode, monkeypatch, mode):
    identify(monkeypatch)
    stub_osd(monkeypatch, 0, 0.0)
    monkeypatch.setattr(config, "READER_VLM_INPUT", mode)
    rid = pipeline.process_page(to_png(skewed(marked_page(), 2)), 0, None).extraction_result_id
    out = look(rid, "nature_of_goods")
    assert out["status"] == "located" and "ZEPHYRQUARTZ" in ink_under(rid, out["boxes"][0])


def test_a_matched_template_records_its_boxes_on_the_stored_image_upright_or_rotated(page_mode, monkeypatch):
    template = get_latest_template("air_waybill")
    identify(monkeypatch, template)
    stub_osd(monkeypatch, 0, 0.0)
    upright = pipeline.process_page(to_png(marked_page()), 0, None).extraction_result_id
    stub_osd(monkeypatch, 90)
    sideways = pipeline.process_page(to_png(turned_ccw(marked_page(), 90)), 0, None).extraction_result_id
    a, b = meta_of(upright), meta_of(sideways)
    assert a["matched"] and b["matched"] and set(a["boxes"]) == {f.id for f in template.fields}
    assert a["size"] == b["size"]
    for field_id, box in a["boxes"].items():
        assert b["boxes"][field_id] == pytest.approx(box, abs=0.01)


def test_recorded_boxes_follow_the_alignment_and_the_registration_shift():
    fields = [TemplateField(id=i, label=i, bbox=(0.1, 0.1, 0.3, 0.2), data_type="string", confidence_floor=0.8) for i in ("a", "b")]
    template = SimpleNamespace(fields=fields)
    moved = pipeline._field_boxes(template, Alignment(sx=1.0, tx=0.05, sy=0.9, ty=0.0, landmarks=8, rms=0.0, matched=(), _rows=np.empty((0, 4))), {"b": (0.0, 0.01)})
    assert moved["a"] == pytest.approx([0.15, 0.09, 0.35, 0.18], abs=1e-6)
    assert moved["b"] == pytest.approx([0.15, 0.10, 0.35, 0.19], abs=1e-6)
    assert pipeline._field_boxes(template, None)["a"] == [0.1, 0.1, 0.3, 0.2]
