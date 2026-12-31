import io
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from app import config
from app.models.text_layer import TextLayer, TextWord
from app.modules import field_extraction, grounding, locate, paddle_ocr
from app.schemas.template import TemplateField
from tests.page_fixtures import _font


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(config, "OCR_BACKEND", "paddleocr")
    locate._words_cached.cache_clear()
    locate._region_cached.cache_clear()
    paddle_ocr._engine.cache_clear()
    yield
    locate._words_cached.cache_clear()
    locate._region_cached.cache_clear()


def page():
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(buf, "PNG")
    return buf.getvalue()


def box(x):
    return [[x, 10], [x + 20, 10], [x + 20, 30], [x, 30]]


def output(*lines):
    """RapidOCR 3.x output: each line is a list of (word, score, quadrilateral)."""
    if not lines:
        return SimpleNamespace(txts=None, word_results=(("", 1.0, None),))
    return SimpleNamespace(txts=tuple(" ".join(w for w, _, _ in line) for line in lines), word_results=tuple(tuple(line) for line in lines))


def field():
    return TemplateField(id="test", label="Test", bbox=(.1, .1, .5, .5), data_type="string", confidence_floor=.75)


def test_word_geometry_confidence_and_cached_grounding(monkeypatch):
    engine = Mock(return_value=output([("A", .8, box(20)), ("B", .9, box(80))]))
    monkeypatch.setattr(paddle_ocr, "_engine", lambda: engine)
    assert locate.page_words_with_confidence(page()) == (
        ("A", (.1, .1, .2, .3), 80), ("B", (.4, .1, .5, .3), 90))
    assert grounding.page_text(page(), None).ocr == "a b"
    assert engine.call_count == 1


def test_region_coordinates_and_crop(monkeypatch):
    read = Mock(return_value=(("TEST", (0, 0, .5, 1), 92),))
    monkeypatch.setattr(paddle_ocr, "read", read)
    assert locate.region_words_with_confidence(page(), (.2, .2, .8, .7)) == [("TEST", (.2, .2, .5, .7), 92)]
    assert read.call_args.args[0].size == (360, 150)
    result = field_extraction.extract_field(Image.open(io.BytesIO(page())), field())
    assert result.raw_text == "TEST" and result.aggregate_confidence == 92 and result.psm_used == 0
    assert read.call_count == 2


@pytest.mark.parametrize("failure", ["missing", "empty", "error", "invalid"])
def test_fallback_is_one_tesseract_read_per_page(monkeypatch, failure, caplog):
    if failure == "missing":
        monkeypatch.setattr(paddle_ocr, "version", Mock(side_effect=ImportError("SECRET")))
    else:
        result = output([("SECRET", float("nan"), box(0))]) if failure == "invalid" else output()
        engine = Mock(return_value=result, side_effect=RuntimeError("SECRET") if failure == "error" else None)
        monkeypatch.setattr(paddle_ocr, "_engine", lambda: engine)
    data = dict(text=["fallback"], conf=[85], left=[0], top=[0], width=[20], height=[10])
    fallback = Mock(return_value=data)
    monkeypatch.setattr(locate.pytesseract, "image_to_data", fallback)
    assert locate.page_words(page()) == (("fallback", (0, 0, .1, .1)),)
    assert grounding.page_text(page(), None).ocr == "fallback"
    assert fallback.call_count == 1
    assert field_extraction.extract_field(Image.open(io.BytesIO(page())), field()).raw_text == "fallback"
    assert "SECRET" not in caplog.text


def test_backend_isolation_and_native_layer(monkeypatch):
    read = Mock(return_value=(("trial", (0, 0, 1, 1), 90),))
    monkeypatch.setattr(paddle_ocr, "read", read)
    native = TextLayer(words=(TextWord("PDF", (0, 0, 1, 1)),))
    assert grounding.page_text(page(), native, ocr=False).layer == "pdf"
    read.assert_not_called()
    assert locate.page_words(page())[0][0] == "trial"
    monkeypatch.setattr(config, "OCR_BACKEND", "tesseract")
    monkeypatch.setattr(locate.pytesseract, "image_to_data", lambda *a, **k: dict(text=[], conf=[], left=[], top=[], width=[], height=[]))
    assert locate.page_words(page()) == ()
    assert read.call_count == 1


def test_pieces_split_at_a_visual_gap_are_joined_into_their_token(monkeypatch):
    split = SimpleNamespace(txts=("AIR WAYBILL",), word_results=((("AIR", .9, box(0)), ("W", .7, box(40)), ("AYBILL", .9, box(60))),))
    monkeypatch.setattr(paddle_ocr, "_engine", lambda: Mock(return_value=split))
    words = paddle_ocr.read(Image.new("RGB", (200, 100), "white"))
    assert [w for w, _, _ in words] == ["AIR", "WAYBILL"]
    assert words[1][1] == pytest.approx((.2, .1, .4, .3)) and words[1][2] == pytest.approx(80)  # union of its two boxes, mean score


@pytest.mark.parametrize("bad", [
    output([("A", .9, None)]),  # a word without its own box: never fall back to the line box
    SimpleNamespace(txts=("A B",), word_results=((("AC", .9, box(0)),),)),  # pieces that do not spell the line
    SimpleNamespace(txts=("A B",), word_results=((("AB", .9, box(0)),),)),  # one piece straddling two tokens: no shared box
    SimpleNamespace(txts=("A", "B"), word_results=((("A", .9, box(0)),),)),  # a line without its words
])
def test_word_boxes_that_do_not_match_the_lines_reject_the_read(monkeypatch, bad):
    monkeypatch.setattr(paddle_ocr, "_engine", lambda: Mock(return_value=bad))
    assert paddle_ocr.read(Image.new("RGB", (200, 100), "white")) == ()


@pytest.mark.skipif(os.getenv("TEST_PADDLEOCR") != "1", reason="requires optional model package")
def test_real_offline_model():
    image = Image.new("RGB", (420, 120), "white")
    ImageDraw.Draw(image).text((40, 12), "12345", font=_font(60), fill="black")
    words = paddle_ocr.read(image)
    assert [w[0] for w in words] == ["12345"]
    assert 0 < words[0][2] <= 100


def test_the_scorer_reads_the_page_with_tesseract_whatever_the_backend(tmp_path, monkeypatch):
    from scripts import score_real

    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / "d1.png").write_bytes(page())
    monkeypatch.setattr(score_real, "EVAL", tmp_path)
    monkeypatch.setattr(paddle_ocr, "read", Mock(return_value=(("paddle", (0, 0, 1, 1), 90),)))
    monkeypatch.setattr(grounding.pytesseract, "image_to_string", Mock(return_value="Tesseract"))
    assert score_real._page_text("dev", {"doc_id": "d1", "file": "d1.png"}).ocr == "tesseract"


def test_the_scorer_ignores_a_page_cache_that_does_not_name_its_backend(tmp_path, monkeypatch):
    from scripts import score_real

    (tmp_path / "dev" / "_pagetext").mkdir(parents=True)
    (tmp_path / "dev" / "_pagetext" / "d1.json").write_text('{"layer": "", "ocr": "paddle"}', encoding="utf-8")
    (tmp_path / "dev" / "d1.png").write_bytes(page())
    monkeypatch.setattr(score_real, "EVAL", tmp_path)
    monkeypatch.setattr(grounding.pytesseract, "image_to_string", Mock(return_value="Tesseract"))
    assert score_real._page_text("dev", {"doc_id": "d1", "file": "d1.png"}).ocr == "tesseract"
