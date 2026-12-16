"""Page scan + template scan on a matched page (Stages 4-5): AI-guided overflow (box_assign.TemplateScan.extend_to), the template box
counting as field association (TEMPLATE_BOX_ASSOCIATION) and a text layer's characters winning over the page engines (TEMPLATE_COMBINE).
Synthetic layouts only."""

import pytest

from app import config
from app.models.text_layer import TextLayer, TextWord
from app.modules import box_assign, page_layer, validators
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_tiers import tier_fields
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import form, page_string

BOXES = {"gross_weight": (0.20, 0.46, 0.33, 0.49), "chargeable_weight": (0.34, 0.46, 0.50, 0.49), "shipper_name": (0.07, 0.06, 0.11, 0.08),
         "pieces_rcp": (0.07, 0.46, 0.19, 0.49)}


def _scan(words, *, aligned=True, registered=frozenset(), boxes=BOXES, source_layer=True):
    fields = [f.model_copy(update={"bbox": boxes[f.id]}) for f in AIR_WAYBILL.fields if f.id in boxes]
    layer = page_layer.build(None, TextLayer(words=tuple(TextWord(t, b) for t, b in words)), image_rulings=False)
    if not source_layer:
        layer.source = "ocr"
    return box_assign.scan(layer, fields, anchors_passed=True, aligned=aligned, registered=registered)


def _key(t):
    return validators.comparable("text", t).replace(" ", "")


def _eq(a, b):
    return validators.same_after_normalising("text", a, b)


# ------------------------------------------------------------------------------------------------ AI-guided overflow

def _gapped():
    """The shipper's name printed with a gap wider than growth crosses between its first word and the rest."""
    from tests.layout_fixtures import line
    return form(values={"shipper_name": ("ACME", 0.08, 0.066)}) + line("TEST EXPORTS", 0.08 + 4 * 0.0075 + 0.03, 0.066)


def test_a_box_region_is_extended_over_the_words_that_continue_it():
    scan = _scan(_gapped())
    assert scan.text("shipper_name") == "ACME"  # growth stops at the wide gap
    ext = scan.extend_to("shipper_name", "ACME TEST EXPORTS", _key, _eq)
    assert ext is not None and ext.value == "ACME TEST EXPORTS" and "ai_extended" in ext.flags


def test_an_extension_never_jumps_over_another_fields_words():
    scan = _scan(form())
    # the chargeable weight's word sits between the gross weight's box and the rate: reaching "2.50" would mean jumping over it
    assert scan.extend_to("gross_weight", "250.0 300.0", _key, _eq) is None


def test_an_extension_must_continue_the_target_word_for_word():
    scan = _scan(_gapped())
    assert scan.extend_to("shipper_name", "ACME TRADING", _key, _eq) is None


# ------------------------------------------------------------------------------------------------ association and approval

@pytest.fixture()
def combine(monkeypatch):
    monkeypatch.setattr(config, "TEMPLATE_COMBINE", True)


def _tiers(primary, words, scan, others=None, layout_words=None):
    others = others if others is not None else {"p2": dict(primary), "crop": {fid: scan.text(fid) for fid in scan.assignments}}
    layout_words = layout_words if layout_words is not None else words
    return tier_fields(AIR_WAYBILL, {fid: (v, v) for fid, v in primary.items()}, "p1", others, PageText(layer="", ocr=page_string(words)),
                       PageLayout(layout_words, AIR_WAYBILL.fields), scan=scan, template_reader="crop")


def test_a_text_layer_that_disagrees_with_the_engines_is_kept_and_sent_to_review(combine):
    words = form()
    t = _tiers({"gross_weight": "256.0"}, words, _scan(words), others={"p2": {"gross_weight": "256.0"}, "crop": {"gross_weight": "250.0"}})["gross_weight"]
    assert t.value == "250.0" and t.tier == "review" and "template_text_disagrees" in t.reasons


def test_an_ocr_page_does_not_overrule_the_engines(combine):
    words = form()
    scan = _scan(words, source_layer=False)
    t = _tiers({"gross_weight": "256.0"}, words, scan, others={"p2": {"gross_weight": "256.0"}, "crop": {"gross_weight": "250.0"}})["gross_weight"]
    assert t.value == "256.0" and "template_text_disagrees" not in t.reasons
