"""The page word layer (app/modules/page_layer.py): lines, segments, column blocks and ruling lines. Synthetic pages only."""

import io

import fitz
from PIL import Image, ImageDraw

from app.models.text_layer import TextLayer, TextWord
from app.modules import page_layer
from app.modules.ingestion import extract_text_layers

CW, H = 0.0075, 0.010  # character width and word height of the synthetic words


def _line(text: str, x: float, y: float) -> list[TextWord]:
    out = []
    for token in text.split():
        out.append(TextWord(token, (x, y, x + CW * len(token), y + H)))
        x += CW * len(token) + 0.005
    return out


def _layer(words: list[TextWord]) -> page_layer.PageLayer:
    return page_layer.build(None, TextLayer(words=tuple(words)), image_rulings=False)


def _texts(layer, indexes):
    return " ".join(layer.words[i].text for i in indexes)


def test_words_are_grouped_into_lines_top_to_bottom_left_to_right():
    layer = _layer(_line("SECOND LINE", 0.10, 0.30) + _line("FIRST LINE", 0.10, 0.20) + [TextWord("TAIL", (0.30, 0.201, 0.33, 0.211))])
    assert [_texts(layer, line) for line in layer.lines] == ["FIRST LINE TAIL", "SECOND LINE"]


def test_a_wide_gap_splits_a_line_into_segments():
    layer = _layer(_line("LEFT CELL", 0.05, 0.20) + _line("RIGHT CELL", 0.50, 0.20))
    assert len(layer.lines) == 1
    assert [_texts(layer, s) for s in layer.segments] == ["LEFT CELL", "RIGHT CELL"]


def test_stacked_segments_form_column_blocks():
    words = (_line("99 HARBOUR ROAD", 0.05, 0.20) + _line("TESTCITY", 0.05, 0.215) + _line("NOWHERE 12345", 0.05, 0.230)
             + _line("ACCOUNT NOTE", 0.55, 0.20) + _line("SECOND NOTE", 0.55, 0.215)
             + _line("FAR BELOW", 0.05, 0.40))
    layer = _layer(words)
    blocks = [" / ".join(_texts(layer, layer.segments[s]) for s in b) for b in layer.blocks]
    assert "99 HARBOUR ROAD / TESTCITY / NOWHERE 12345" in blocks
    assert "ACCOUNT NOTE / SECOND NOTE" in blocks
    assert "FAR BELOW" in blocks and len(blocks) == 3


def _ruled_form() -> bytes:
    """A 1000 x 1000 page with a 2 x 2 grid of ruled cells and a word in one of them."""
    img = Image.new("L", (1000, 1000), 255)
    d = ImageDraw.Draw(img)
    for y in (100, 300, 500):
        d.line([(100, y), (900, y)], fill=0, width=3)
    for x in (100, 500, 900):
        d.line([(x, 100), (x, 500)], fill=0, width=3)
    d.text((150, 180), "VALUE", fill=0)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_ruling_lines_are_detected_on_a_ruled_form():
    h, v = page_layer.detect_rulings(_ruled_form())
    ys = sorted(round(y, 2) for _x0, y, _x1 in h)
    xs = sorted(round(x, 2) for x, _y0, _y1 in v)
    assert ys == [0.1, 0.3, 0.5] and xs == [0.1, 0.5, 0.9]


def test_the_ruled_cell_around_a_box_and_the_lines_between_words():
    layer = page_layer.PageLayer(words=[], source="ocr")
    layer.rulings_h, layer.rulings_v = page_layer.detect_rulings(_ruled_form())
    cell = layer.cell_around((0.15, 0.15, 0.25, 0.2))
    assert cell is not None and [round(c, 2) for c in cell] == [0.1, 0.1, 0.5, 0.3]
    assert layer.cell_around((0.15, 0.6, 0.25, 0.7)) is None  # below the grid: not enclosed
    assert round(layer.vertical_between(0.3, 0.7, 0.2), 2) == 0.5  # crossing the middle border
    assert layer.vertical_between(0.2, 0.4, 0.2) is None
    assert round(layer.horizontal_between(0.2, 0.4, 0.3), 2) == 0.3


def test_a_pdfs_drawn_lines_come_with_its_text_layer():
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((80, 120), "CONSIGNEE TEST", fontsize=10)
    page.draw_line((60, 100), (540, 100))
    page.draw_line((60, 100), (60, 300))
    page.draw_rect(fitz.Rect(300, 100, 540, 300))
    layer = extract_text_layers(doc.tobytes())[0]
    kinds = sorted(k for k, *_ in layer.rulings)
    assert layer.words and kinds.count("h") >= 3 and kinds.count("v") >= 3
    built = page_layer.build(None, layer, image_rulings=False)
    assert built.cell_around((0.6, 0.2, 0.7, 0.25)) is not None  # inside the drawn rectangle


def test_a_scan_uses_the_shared_tesseract_words(monkeypatch):
    monkeypatch.setattr(page_layer.locate, "page_words_with_confidence", lambda image: (("WORD", (0.1, 0.1, 0.2, 0.12), 91.0),))
    layer = page_layer.build(b"image", None, image_rulings=False)
    assert layer.source == "ocr" and layer.words[0].conf == 91.0 and layer.lines == [[0]]
