"""air_waybill_acn (scripts/waybill_forms.py): whole-cell boxes for the form that prints "(Air Consignment note)". Synthetic words only."""

import itertools
import json
from pathlib import Path

import pytest

from app.models.text_layer import TextLayer, TextWord
from app.modules import box_assign, page_layer
from app.schemas import document_types
from scripts import seed_templates
from scripts.seed_templates import AIR_WAYBILL
from scripts.waybill_forms import AIR_WAYBILL_ACN

FIELDS = {f.id: f for f in AIR_WAYBILL_ACN.fields}


def test_it_carries_every_air_waybill_field_with_the_same_settings():
    assert set(FIELDS) == {f.id for f in AIR_WAYBILL.fields}
    for f in AIR_WAYBILL.fields:
        assert (FIELDS[f.id].risk, FIELDS[f.id].aliases, FIELDS[f.id].compare_as) == (f.risk, f.aliases, f.compare_as)


def test_it_is_written_only_when_named():
    ids = lambda ts: [t.template_id for t in ts]  # noqa: E731
    assert "air_waybill_acn" not in ids(seed_templates.ALL_TEMPLATES) and "air_waybill_acn" not in ids(seed_templates.select(None))
    assert ids(seed_templates.select("air_waybill,air_waybill_acn")) == ["air_waybill", "air_waybill_acn"]
    assert "air_waybill_acn" in AIR_WAYBILL.hints.yields_to  # a page that passes both is this form; no effect while it is not stored


def test_no_two_boxes_claim_the_same_place():
    direct = [f for f in AIR_WAYBILL_ACN.fields if f.from_field is None]
    for a, b in itertools.combinations(direct, 2):
        w = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
        h = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
        assert w <= 1e-9 or h <= 1e-9, (a.id, b.id)


def test_its_landmarks_are_words_of_known_headings_only():
    from app.modules.alignment import normalize_word

    layout = document_types.AIR_WAYBILL.layout
    phrases = [*layout.other_labels, *layout.footer_captions, *(p for a in layout.anchored.values() for p in a[:2]), *(x for f in AIR_WAYBILL.fields for x in f.aliases)]
    known = {normalize_word(w) for p in phrases for w in p.split()} | {normalize_word(p) for p in phrases}
    words = {x["text"] for x in json.loads((Path(seed_templates.__file__).parent / "landmarks" / "air_waybill_acn.json").read_text(encoding="utf-8"))}
    from rapidfuzz import fuzz, process
    unknown = {w for w in words if process.extractOne(w, known, scorer=fuzz.ratio)[1] < 80}
    assert not unknown  # no name, place or number of any document


@pytest.mark.parametrize("field_id, value, x", [
    ("prepaid_weight_charge", "1234.00", 0.150), ("gross_weight", "12.500", 0.155), ("total_charge", "1234.00", 0.600),
    ("declared_value_carriage", "NVD", 0.755),
])
def test_an_amount_set_to_the_right_of_its_cell_is_read(field_id, value, x):
    """The reason for the template: boxes cut around a left-aligned value miss the same amount right-aligned in a wider cell."""
    b = FIELDS[field_id].bbox
    cy = (b[1] + b[3]) / 2
    layer = page_layer.build(None, TextLayer(words=(TextWord(value, (x, cy - 0.005, x + 0.05, cy + 0.005)),)), image_rulings=False)
    assert box_assign.assign(layer, AIR_WAYBILL_ACN.fields, document_type=document_types.AIR_WAYBILL)[field_id].value == value
