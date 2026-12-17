"""POST /templates/test-assign: the template scan of boxes being drawn, run on the sample image (Stage 7). Synthetic image, real Tesseract."""

import io
import json

from PIL import Image, ImageDraw

from app.modules import auth
from tests.page_fixtures import A4_200DPI, _font


def _sample() -> bytes:
    width, height = A4_200DPI  # a page at scanning resolution, text at form size
    page = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(page)
    draw.text((0.10 * width, 0.20 * height), "ACME TEST EXPORTS LIMITED", fill="black", font=_font(28))
    draw.text((0.10 * width, 0.50 * height), "1835", fill="black", font=_font(28))
    buf = io.BytesIO()
    page.save(buf, "PNG")
    return buf.getvalue()


def test_the_preview_reads_past_a_box_and_marks_what_it_read_outside(client):
    fields = [{"id": "shipper_name", "label": "Shipper", "bbox": [0.09, 0.19, 0.23, 0.215]},  # the box holds the first words only
              {"id": "gross_weight", "label": "Gross Weight", "bbox": [0.09, 0.49, 0.20, 0.515]}]
    r = client.post("/templates/test-assign", files={"file": ("s.png", _sample(), "image/png")}, data={"fields": json.dumps(fields)})
    assert r.status_code == 200, r.text
    out = r.json()["fields"]
    assert out["shipper_name"]["value"] == "ACME TEST EXPORTS LIMITED" and "overflow_right" in out["shipper_name"]["flags"]
    assert any(w["overflow"] for w in out["shipper_name"]["words"]) and not all(w["overflow"] for w in out["shipper_name"]["words"])
    assert out["gross_weight"]["value"] == "1835" and out["gross_weight"]["contested"] == []




def test_the_preview_has_an_access_rule():
    assert auth.RULES[("POST", "/templates/test-assign")] == "templates:write"


def test_malformed_fields_are_a_422(client):
    r = client.post("/templates/test-assign", files={"file": ("s.png", _sample(), "image/png")}, data={"fields": "not json"})
    assert r.status_code == 422
