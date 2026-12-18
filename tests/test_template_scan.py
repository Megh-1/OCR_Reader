"""The template reader with TEMPLATE_ASSIGN=grow (field_extraction + box_assign): overflow recovered on a text layer and on a scan, the
3x cell re-read when the page words miss a cell, derived fields applied after, and crop unchanged by default. Synthetic data only."""

import io

from PIL import Image

from app import config
from app.models.text_layer import TextLayer, TextWord
from app.modules import field_extraction, locate
from app.modules.field_extraction import extract_fields, extract_fields_from_text_layer
from app.schemas.template import TemplateField, TemplateHints

CW, H = 0.0075, 0.010


def _line(text, x, y):
    out = []
    for token in text.split():
        out.append(TextWord(token, (x, y, x + CW * len(token), y + H)))
        x += CW * len(token) + 0.005
    return out


def _field(fid, bbox, **extra):
    return TemplateField(id=fid, label=fid.replace("_", " ").title(), bbox=tuple(bbox), data_type="string", confidence_floor=0.6, **extra)


def _template(monkeypatch, fields):
    template = type("T", (), {"fields": fields, "template_id": "t", "version": 1, "hints": TemplateHints()})()
    monkeypatch.setattr(field_extraction, "get_template_version", lambda *a: template)


FIELDS = [
    _field("shipper_name", (0.09, 0.19, 0.15, 0.215)),
    _field("goods", (0.09, 0.49, 0.30, 0.512), multiline=True),
    _field("hs", (0.09, 0.49, 0.30, 0.512), from_field="goods", extract_pattern=r"HS CODE:\s*(\d+)"),
]
WORDS = _line("ACME TEST EXPORTS", 0.10, 0.20) + _line("SPARE PARTS", 0.10, 0.50) + _line("HS CODE: 610910", 0.10, 0.514)


def test_configuration_b_is_the_default():
    assert (config.TEMPLATE_ASSIGN, config.TEMPLATE_COMBINE, config.TEMPLATE_BOX_ASSOCIATION, config.TEMPLATE_HINT_FALLBACK) == (
        "grow_digital", True, True, True)
    assert config.template_grows(text_layer=True) and not config.template_grows(text_layer=False)  # scans and photos keep crop


def test_crop_cuts_an_overflowing_value(monkeypatch):
    _template(monkeypatch, FIELDS)
    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", "crop")
    out = extract_fields_from_text_layer("t", 1, TextLayer(words=tuple(WORDS)))
    assert out["shipper_name"].raw_text == "ACME" and out["shipper_name"].assignment is None  # cut off at the box


def test_grow_reads_the_overflow_and_applies_the_field_options_after(monkeypatch):
    _template(monkeypatch, FIELDS)
    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", "grow")
    out = extract_fields_from_text_layer("t", 1, TextLayer(words=tuple(WORDS)))
    assert out["shipper_name"].raw_text == "ACME TEST EXPORTS" and out["shipper_name"].aggregate_confidence == 100.0
    assert out["shipper_name"].assignment["source"] == "page_words" and "overflow_right" in out["shipper_name"].assignment["flags"]
    assert out["goods"].raw_text == "SPARE PARTS HS CODE: 610910"
    assert out["hs"].raw_text == "610910" and out["hs"].assignment["source"] == "page_words"


def _blank_png() -> bytes:
    buf = io.BytesIO()
    Image.new("L", (400, 400), 255).save(buf, "PNG")
    return buf.getvalue()


def test_grow_on_a_scan_uses_the_page_words_with_their_confidence(monkeypatch):
    _template(monkeypatch, FIELDS[:1])
    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", "grow")
    monkeypatch.setattr(locate, "page_words_with_confidence", lambda image: tuple((w.text, w.bbox, 80.0) for w in WORDS[:3]))
    out = extract_fields("t", 1, _blank_png())
    assert out["shipper_name"].raw_text == "ACME TEST EXPORTS" and out["shipper_name"].aggregate_confidence == 80.0
    assert out["shipper_name"].source == "ocr" and out["shipper_name"].assignment["words"] == "ocr"


def test_a_cell_the_page_words_missed_is_read_again_at_3x(monkeypatch):
    _template(monkeypatch, FIELDS[:1])
    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", "grow")
    monkeypatch.setattr(locate, "page_words_with_confidence", lambda image: ())
    asked = []

    def reread(image, area):
        asked.append(area)
        return [("ACME", (0.10, 0.20, 0.13, 0.21), 70.0), ("TEST", (0.135, 0.20, 0.165, 0.21), 90.0)]

    monkeypatch.setattr(locate, "region_words_with_confidence", reread)
    out = extract_fields("t", 1, _blank_png())
    assert asked == [(0.09, 0.19, 0.15, 0.215)]  # the drawn box: no ruled cell on this page
    assert out["shipper_name"].raw_text == "ACME TEST" and out["shipper_name"].aggregate_confidence == 80.0
    assert out["shipper_name"].assignment["source"] == "cell_reread"


def test_when_nothing_is_found_the_box_is_read_as_before(monkeypatch):
    _template(monkeypatch, FIELDS[:1])
    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", "grow")
    monkeypatch.setattr(locate, "page_words_with_confidence", lambda image: ())
    monkeypatch.setattr(locate, "region_words_with_confidence", lambda image, area: [])
    monkeypatch.setattr(field_extraction, "extract_field", lambda image, field: field_extraction.FieldExtractionResult(field.id, "", [], 0.0, 7))
    out = extract_fields("t", 1, _blank_png())
    assert out["shipper_name"].raw_text == "" and out["shipper_name"].assignment["source"] == "crop"
