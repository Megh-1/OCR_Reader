"""Page-first mode through process_page: page engines read a page no template matched, and it is never refused for that reason."""

import io
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

import app.modules.pipeline as pipeline
from app import config
from app.modules import page_pipeline
from app.modules.grounding import PageText
from app.modules.page_reader import FIELD_IDS, PageRead, ReadField
from app.modules.vlm_reader.engines import EngineSpec
from scripts.seed_templates import AIR_WAYBILL, seed
from tests.layout_fixtures import HEADINGS, VALUES, form
from tests.page_fixtures import A4_200DPI, TEXT, _font

GOOD_AWB = "176-06480751"
SPECS = [EngineSpec(name=n, kind="openai_compatible", role="page", url="http://x.invalid/v1", model="m") for n in ("page_a", "page_b")]


@pytest.fixture(scope="module", autouse=True)
def _seeded():
    seed([AIR_WAYBILL])


@pytest.fixture()
def page_mode(monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(pipeline, "identify_document_type", lambda *a, **k: SimpleNamespace(confirmed=False, reason="no_match", template_id=None, version=None, alignment=None))
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr=f"waybill {GOOD_AWB} emirates"))
    monkeypatch.setattr(page_pipeline, "page_words", lambda *a, **k: form())  # the page's words with their positions


def _page() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 1100), "white").save(buf, "PNG")
    return buf.getvalue()


def _read(engine: str, values: dict[str, str], ok: bool = True) -> PageRead:
    fields = {fid: ReadField(value=values.get(fid, ""), source_text=values.get(fid, "")) for fid in FIELD_IDS}
    return PageRead(fields=fields, ok=ok, reason=None if ok else "reader_failed", engine=engine)


def test_an_unmatched_page_is_read_by_the_page_engines_and_stored_with_evidence(page_mode, monkeypatch):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {"awb_number": GOOD_AWB})])
    page = pipeline.process_page(_page(), 0, None)
    assert page.confirmed and page.reader == "page" and page.result.template_matched is False and page.result.template_id == "air_waybill"
    f = page.result.fields["awb_number"]
    assert f.approval_tier == "auto" and f.engines == ["page_a", "page_b"] and f.grounded is True and f.agreed is True and f.source_text == GOOD_AWB
    assert f.field_associated is True and f.association["status"] == "confirmed" and f.association["value_boxes"]
    assert page.result.fields["shipper_name"].approval_tier != "auto"  # blank
    assert page.review_queue_id is None


def test_experimental_scan_needs_review_even_when_both_engines_agree(page_mode, monkeypatch):
    monkeypatch.setattr(config, "OCR_BACKEND", "paddleocr")
    monkeypatch.setattr(page_pipeline, "read_pages", lambda *args: [_read(e, {"awb_number": GOOD_AWB}) for e in ("page_a", "page_b")])
    page = pipeline.process_page(_page(), 0, None)
    assert page.result.fields["awb_number"].approval_tier == "spot_check"
    assert page.spot_check_queue_ids


def test_one_engine_down_the_others_still_read_the_page_but_nothing_is_auto(page_mode, monkeypatch):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {}, ok=False)])
    page = pipeline.process_page(_page(), 0, None)
    assert page.confirmed and page.reader == "page"
    assert all(f.approval_tier != "auto" for f in page.result.fields.values())
    assert "single_reader" in page.result.fields["awb_number"].reasons


def test_disagreement_is_a_field_review(page_mode, monkeypatch):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {"awb_number": "176-05077439"})])
    page = pipeline.process_page(_page(), 0, None)
    assert page.result.fields["awb_number"].approval_tier == "review" and page.result.fields["awb_number"].needs_review
    assert page.field_review_queue_ids and page.result.overall_status == "needs_review"


def test_every_engine_down_on_an_unmatched_page_is_refused_as_before(page_mode, monkeypatch):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", {}, ok=False), _read("page_b", {}, ok=False)])
    page = pipeline.process_page(_page(), 0, None)
    assert not page.confirmed and page.reason == "no_match"


def test_page_mode_is_off_without_engines(monkeypatch):
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", [])
    assert not page_pipeline.enabled()
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a"])
    monkeypatch.setattr(config, "READER_MODE", "template")
    assert not page_pipeline.enabled()


def test_the_export_reports_template_id_null_for_an_unmatched_page(page_mode, monkeypatch, client):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {"awb_number": GOOD_AWB})])
    page = pipeline.process_page(_page(), 0, None)
    body = client.get(f"/results/{page.extraction_result_id}").json()
    assert body["template_matched"] is False


def test_an_engine_that_did_not_answer_is_named_on_the_page_and_in_the_batch_summary(page_mode, monkeypatch):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {}, ok=False)])
    page = pipeline.process_page(_page(), 0, None)
    assert page.engines_down == ["page_b"]
    from app.modules.page_pipeline import PageFirstRead  # the field exists with an empty default for a page every engine read
    assert PageFirstRead.__dataclass_fields__["engines_down"].default_factory() == []


# ------------------------------------------------------------------------------------------------ a turned page, words read by Tesseract


def _form_page() -> Image.Image:
    """The synthetic form drawn where tests/layout_fixtures puts its words, with a paragraph so orientation detection has text to go on."""
    width, height = A4_200DPI
    page = Image.new("RGB", (width, height), "white")
    draw, font = ImageDraw.Draw(page), _font(28)
    for text, x, y in [*HEADINGS.values(), *VALUES.values()]:
        draw.text((x * width, y * height), text, fill="black", font=font)
    for i in range(0, len(TEXT), 8):
        draw.text((0.08 * width, (0.58 + i / 8 * 0.022) * height), " ".join(TEXT[i:i + 8]), fill="black", font=font)
    return page


@pytest.fixture()
def real_words(monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(pipeline, "identify_document_type", lambda *a, **k: SimpleNamespace(confirmed=False, reason="no_match", template_id=None, version=None, alignment=None))


@pytest.mark.parametrize("turn", [0, 90, 180])
def test_a_turned_page_is_associated_in_the_upright_pages_coordinates(real_words, monkeypatch, turn):
    """Both fake engines read the same values, one pair of them exchanged: only the value under its own heading is approved."""
    values = {"gross_weight": "250.0", "chargeable_weight": "300.0", "total_charge": "812.00"}  # the total is the prepaid total
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", values), _read("page_b", values)])
    buf = io.BytesIO()
    _form_page().rotate(turn, expand=True, fillcolor="white").save(buf, "PNG")

    page = pipeline.process_page(buf.getvalue(), 0, None)

    gross, total = page.result.fields["gross_weight"], page.result.fields["total_charge"]
    assert gross.approval_tier == "auto" and gross.field_associated is True, gross.reasons
    x0, y0, _x1, _y1 = gross.association["value_boxes"][0]
    assert abs(x0 - VALUES["gross_weight"][1]) < 0.02 and abs(y0 - VALUES["gross_weight"][2]) < 0.02  # where the upright page prints it
    assert total.grounded is True and total.agreed is True and total.field_associated is False and total.approval_tier == "spot_check"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_a_gross_weight_read_from_the_chargeable_weight_box_is_not_approved(real_words, monkeypatch, turn):
    """Both fake engines copy the chargeable weight into the gross weight. The value is on the page and they agree; Tesseract's words show it
    under the wrong heading, so it is held, while the chargeable weight itself is approved."""
    values = {"gross_weight": VALUES["chargeable_weight"][0], "chargeable_weight": VALUES["chargeable_weight"][0]}
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [_read("page_a", values), _read("page_b", values)])
    buf = io.BytesIO()
    _form_page().rotate(turn, expand=True, fillcolor="white").save(buf, "PNG")

    page = pipeline.process_page(buf.getvalue(), 0, None)

    gross, chargeable = page.result.fields["gross_weight"], page.result.fields["chargeable_weight"]
    assert gross.grounded is True and gross.agreed is True  # value presence and agreement alone would have approved it
    assert gross.field_associated is False and gross.approval_tier == "spot_check"
    assert gross.association["reason"] == "value_in_another_field" and "value_in_another_field" in gross.reasons
    assert chargeable.field_associated is True and chargeable.approval_tier == "auto", chargeable.reasons
