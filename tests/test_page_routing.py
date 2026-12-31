"""Synthetic packets and worker recovery. No real PDFs or model server."""
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import JSON, select

from app import config
from app.modules import batch, page_routing
from app.db import SessionLocal
from app.models.batch import BatchDocumentRecord
from app.modules.pipeline import PageResult
from app.modules.review_queue import reader_by_result
from tests.test_batch import image, redis_conn, run_worker, status, submit  # noqa: F401


AWB = [("AIR WAYBILL", .09, 94), ("Chargeable weight", .46, 93)]
COVER = [("Cover sheet", .06, 96), ("Documents enclosed", .4, 88), ("Pages enclosed", .55, 99)]
GOODS = [("Nature and Quantity of Goods", .48, 94), ("This page is continued", .60, 96)]
UNREADABLE = []


@pytest.mark.parametrize("allow_skips", [True, False])
def test_packet_keeps_awb_last_duplicates_and_continuation(monkeypatch, allow_skips):
    monkeypatch.setattr(page_routing, "_ocr_lines", Mock(side_effect=[COVER, GOODS, AWB, AWB, UNREADABLE, AWB]))
    plans, elapsed = page_routing.plan([b"page"] * 6, [None] * 6, allow_skips=allow_skips)
    assert elapsed >= 0
    assert [p.classification for p in plans] == ["attachment", "continuation", "awb", "awb", "uncertain", "awb"]
    assert [i for i, p in enumerate(plans) if p.state == "skipped"] == ([0] if allow_skips else [])
    assert [i for i, p in enumerate(plans) if p.skip_candidate] == [0]


@pytest.mark.parametrize("lines", [COVER, COVER + [("AWB 123-45678901", .91, 87)],
                                  COVER + GOODS, [("Cover sheet", .04, 60), *COVER[1:]]])
def test_no_packet_awb_or_conflicting_evidence_keeps_the_page(monkeypatch, lines):
    monkeypatch.setattr(page_routing, "_ocr_lines", Mock(return_value=lines))
    plans, _ = page_routing.plan([b"page"] * 2, [None] * 2, allow_skips=True)
    assert all(not p.skip_candidate and p.state == "extracting" for p in plans)


def test_an_ocr_timeout_leaves_the_page_on_the_full_path(monkeypatch):
    monkeypatch.setattr(page_routing, "_ocr_lines", Mock(side_effect=[AWB, RuntimeError("timed out")]))
    plans, _ = page_routing.plan([b"page"] * 2, [None] * 2, allow_skips=True)
    assert plans[1].state == "extracting" and plans[1].reason == "routing_read_failed"


def test_a_text_layer_cannot_hide_a_raster_waybill(monkeypatch):
    from app.models.text_layer import TextLayer, TextWord

    layer = TextLayer(tuple(TextWord(label, (.1, y, .9, y + .02)) for label, y, _ in COVER))
    monkeypatch.setattr(page_routing, "_ocr_lines", Mock(return_value=AWB))
    plans, _ = page_routing.plan([b"scan", b"hybrid"], [None, layer], allow_skips=True)
    assert all(p.classification == "awb" and not p.skip_candidate for p in plans)


def test_real_tesseract_recognizes_a_generated_attachment():
    from PIL import Image, ImageDraw
    from tests.page_fixtures import _font
    import io

    image = Image.new("L", (1100, 1430), 255)
    draw = ImageDraw.Draw(image)
    for row, label in [(90, "COMMERCIAL INVOICE"), (370, "Invoice date"), (650, "Subtotal")]:
        draw.text((105, row), label, font=_font(46), fill=0)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    route = page_routing.classify(page_routing._ocr_lines(buf.getvalue()))
    assert route.classification == "attachment" and route.reason == "invoice"


@pytest.mark.parametrize("read_all_pages", [False, True])
def test_worker_accounts_for_every_page_and_supports_full_read(client, redis_conn, monkeypatch, read_all_pages):
    monkeypatch.setattr(batch, "PAGE_ROUTING", "skip_attachments")
    monkeypatch.setattr(batch, "_check_inference", lambda: None)
    monkeypatch.setattr(batch, "prepare_document", lambda *_: ([b"1", b"2", b"3"],
                         SimpleNamespace(filename="packet.pdf", page_count=3), [None] * 3))
    monkeypatch.setattr(page_routing, "_ocr_lines", Mock(side_effect=[COVER, AWB, GOODS]))
    read = Mock(side_effect=lambda _data, index, _type, _layer, **kw: PageResult(
        page_index=index, confirmed=False, reason="no_match"))
    monkeypatch.setattr(batch, "process_page", read)
    res = client.post("/documents/batch", files=[("files", image("packet.pdf"))],
                      data={"read_all_pages": str(read_all_pages).lower()})
    assert res.status_code == 202
    run_worker(redis_conn)
    state = status(client, res.json()["batch_id"])
    doc = state["documents"][0]
    assert doc["status"] == "completed" and doc["page_count"] == doc["pages_done"] == 3
    assert [p["page_index"] for p in doc["result"]["pages"]] == [0, 1, 2]
    assert [call.args[1] for call in read.call_args_list] == ([0, 1, 2] if read_all_pages else [1, 2])
    assert state["summary"]["attachments_skipped"] == (0 if read_all_pages else 1)
    assert "routing_s" in doc["result"]["batch_timing"]


@pytest.mark.parametrize("read_all_pages", [False, True])
def test_client_api_passes_read_all_pages_to_the_worker(client, redis_conn, monkeypatch, read_all_pages):
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", True)
    monkeypatch.setattr(batch, "PAGE_ROUTING", "skip_attachments")
    monkeypatch.setattr(batch, "_check_inference", lambda: None)
    monkeypatch.setattr(batch, "prepare_document", lambda *_: ([b"1", b"2", b"3"],
                         SimpleNamespace(filename="packet.pdf", page_count=3), [None] * 3))
    monkeypatch.setattr(page_routing, "_ocr_lines", Mock(side_effect=[COVER, AWB, GOODS]))
    read = Mock(side_effect=lambda _data, index, _type, _layer, **kw: PageResult(
        page_index=index, confirmed=False, reason="no_match"))
    monkeypatch.setattr(batch, "process_page", read)
    form = {"read_all_pages": "true"} if read_all_pages else {}
    for headers in ({}, {"Idempotency-Key": f"key-{uuid.uuid4().hex}"}):  # both submit paths
        read.reset_mock()
        page_routing._ocr_lines.side_effect = [COVER, AWB, GOODS]
        res = client.post("/api/v1/awbs", files={"file": image("packet.pdf")}, data=form, headers=headers)
        assert res.status_code == 202
        run_worker(redis_conn)
        assert [call.args[1] for call in read.call_args_list] == ([0, 1, 2] if read_all_pages else [1, 2])


def test_retry_reuses_saved_plan_and_skipped_page_export(client, redis_conn, monkeypatch):
    monkeypatch.setattr(batch, "PAGE_ROUTING", "skip_attachments")
    monkeypatch.setattr(batch, "_check_inference", lambda: None)
    monkeypatch.setattr(batch, "prepare_document", lambda *_: ([b"first", b"second", b"last"],
                         SimpleNamespace(filename="packet.pdf", page_count=3), [None] * 3))
    ocr = Mock(side_effect=[AWB, COVER, GOODS])
    monkeypatch.setattr(page_routing, "_ocr_lines", ocr)
    seen = []

    def process(_data, index, _type, _layer, **kwargs):
        seen.append(index)
        if seen == [0, 2]:
            monkeypatch.setattr(batch, "PAGE_ROUTING", "off")
            raise TimeoutError("synthetic worker timeout")
        return PageResult(page_index=index, confirmed=False, reason="no_match")

    monkeypatch.setattr(batch, "process_page", process)
    batch_id = submit(client, image("packet.pdf")).json()["batch_id"]
    run_worker(redis_conn)
    doc = status(client, batch_id)["documents"][0]
    assert seen == [0, 2, 2] and ocr.call_count == 3
    assert doc["attempts"] == 2 and doc["pages_done"] == 3 and doc["status"] == "completed"
    export = client.get(f"/documents/batch/{batch_id}/export").json()
    assert export["summary"]["unrecognised_pages"] == 2
    skipped = export["documents"][0]["pages"][1]
    assert skipped["page_index"] == 1 and skipped["reason"] == "attachment_set_aside"


def test_benchmark_detects_missed_later_waybill_and_invalid_page_inventory(monkeypatch):
    from copy import deepcopy
    from scripts import score_page_routing

    manifest = [{"kind": "digital", "doc_id": "a"}, {"kind": "scan", "doc_id": "b"}]
    monkeypatch.setattr(score_page_routing, "score", lambda *_: {
        "labels_verified": True, "by_kind": {k: {"fields": 33} for k in ("digital", "scan")},
    })

    def page(index, matched):
        return {"index": index, "routing": None, "template_matched": matched,
                "waybill_evidence": False, "engines_down": []}

    def doc(pages):
        return {"status": "ok", "seconds": 4, "queue_s": 1, "routing_pages": pages}

    baseline = {"batch_seconds": 10, "docs": {"a": doc([page(0, True)]), "b": doc([page(0, True), page(1, True)])}}
    routed = deepcopy(baseline)
    r = routed["docs"]["b"]["routing_pages"]
    r[1]["routing"] = {"state": "skipped", "classification": "attachment", "skip_candidate": True}
    r[1]["template_matched"] = False
    expected = {"a": 1, "b": 2}
    checked = score_page_routing.compare(baseline, routed, manifest, expected)["routing"]["by_input"]["scan"]
    assert checked["missed_labelled_pages"] == 0 and checked["missed_baseline_awb_candidates"] == 1
    r.pop()
    with pytest.raises(ValueError, match="page outcomes are missing"):
        score_page_routing.compare(baseline, routed, manifest, expected)


@pytest.mark.parametrize("number", ["157-12345675", "157-1234 5675", "157 DEL 12345675", "157-DEL-1234 5675"])
def test_an_awb_number_in_any_printed_form_keeps_the_page(number):
    # The form prints the serial in two groups of four; a page carrying it is not safely an attachment.
    route = page_routing.classify(COVER + [(number, .91, 87)])
    assert route.classification == "uncertain" and not route.skip_candidate


def test_an_unread_upload_has_no_result_so_reader_lookup_survives(client, redis_conn):  # noqa: F811
    batch_id = submit(client, image("packet.pdf")).json()["batch_id"]
    with SessionLocal() as session:
        query = select(BatchDocumentRecord.result.is_(None)).where(BatchDocumentRecord.batch_id == batch_id)
        assert session.execute(query).scalar_one() is True  # SQL NULL, not the JSON value null
        reader_by_result(session)


def test_a_json_null_result_left_by_older_code_does_not_break_reader_lookup(client, redis_conn):  # noqa: F811
    batch_id = submit(client, image("packet.pdf")).json()["batch_id"]
    with SessionLocal() as session:
        record = session.scalars(select(BatchDocumentRecord).where(BatchDocumentRecord.batch_id == batch_id)).one()
        record.result = JSON.NULL  # what the old upload path stored for every unread document
        session.flush()
        assert session.execute(select(BatchDocumentRecord.result.is_(None)).where(BatchDocumentRecord.id == record.id)).scalar_one() is False
        reader_by_result(session)  # rolled back on exit, so no null row is left behind
