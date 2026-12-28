"""Synthetic packets and worker recovery. No real PDFs or model server."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.modules import batch, page_routing
from app.modules.pipeline import PageResult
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
