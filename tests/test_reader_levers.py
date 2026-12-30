"""TEXT_LAYER_FORMATTING and SECOND_READER_FALLBACK (app/modules/page_tiers.py, docs/error-levers.md). Synthetic values only."""

from types import SimpleNamespace

import pytest

from app import config
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_tiers import tier_fields
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import GOOD_AWB, form, page_string


def _scan(source: str = "text_layer"):
    """A template scan that only says where its words came from: the boxes are read through `others`."""
    return SimpleNamespace(layer=SimpleNamespace(source=source), assignments={}, anchors_passed=True, aligned=True, registered=frozenset(), contested=lambda f: False)


def _tiers(primary, glm=None, template=None, scan=None, words=None):
    others = {}
    if glm is not None:
        others["glm"] = glm
    if template is not None:
        others["template_text_layer"] = template
    words = words or form()
    return tier_fields(AIR_WAYBILL, {k: (v, v) for k, v in primary.items()}, "qwen", others, PageText(layer=page_string(words), ocr=""), PageLayout(words, AIR_WAYBILL.fields),
                       scan=scan, template_reader="template_text_layer" if template is not None else None, page_engines=["glm"] if glm is not None else [])


# ------------------------------------------------------------------------------------------------ the text layer's characters

@pytest.fixture()
def formatting(monkeypatch):
    monkeypatch.setattr(config, "TEXT_LAYER_FORMATTING", True)


def test_the_printed_characters_are_kept_when_only_the_formatting_differs(formatting):
    t = _tiers({"shipper_name": "ACME TEST EXPORTS"}, {"shipper_name": "ACME TEST EXPORTS"}, {"shipper_name": "ACME TEST EXPORTS.,"}, _scan())
    assert t["shipper_name"].value == "ACME TEST EXPORTS.,"


def test_a_real_difference_is_not_formatting(formatting):
    t = _tiers({"shipper_name": "ACME TEST EXPORTS"}, {"shipper_name": "ACME TEST EXPORTS"}, {"shipper_name": "ACME TEST IMPORTS"}, _scan())
    assert t["shipper_name"].value == "ACME TEST EXPORTS"


def test_a_scans_words_are_ocr_not_the_printed_characters(formatting):
    t = _tiers({"shipper_name": "ACME TEST EXPORTS"}, None, {"shipper_name": "ACME TEST EXPORTS.,"}, _scan("ocr"))
    assert t["shipper_name"].value == "ACME TEST EXPORTS"


def test_box_text_that_fails_the_fields_rule_is_not_taken(formatting):
    t = _tiers({"gross_weight": "250.0"}, {"gross_weight": "250.0"}, {"gross_weight": "250.0 KG"}, _scan())  # the same amount, not the field's format
    assert t["gross_weight"].value == "250.0"


# ------------------------------------------------------------------------------------------------ the second reader's value

@pytest.fixture()
def fallback(monkeypatch):
    monkeypatch.setattr(config, "SECOND_READER_FALLBACK", True)


def test_a_value_that_fails_its_rule_is_replaced_by_one_that_passes_and_goes_to_review(fallback):
    t = _tiers({"currency": "QQQ", "awb_number": GOOD_AWB}, {"currency": "THB", "awb_number": GOOD_AWB})["currency"]
    assert t.value == "THB" and t.tier == "review" and "second_reader_used" in t.reasons and t.engines == ["glm"] and t.agreed is False


def test_it_is_never_auto_even_when_the_template_reads_the_same(fallback):
    t = _tiers({"gross_weight": "25O.0"}, {"gross_weight": "250.0"}, {"gross_weight": "250.0"})["gross_weight"]
    assert t.value == "250.0" and t.tier == "review" and t.engines == ["glm", "template_text_layer"]


@pytest.mark.parametrize("primary, second", [
    ("THB", "USD"),  # the primary passes its rule: a disagreement, not a fallback
    ("QQQ", "XQZ"),  # neither passes
    ("QQQ", ""),  # nothing to take
    ("", "THB"),  # a blank fails no rule: whether the field is empty is for a person
])
def test_nothing_is_replaced_otherwise(fallback, primary, second):
    assert _tiers({"currency": primary}, {"currency": second})["currency"].value == primary


def test_only_another_page_engine_is_a_second_reader_here(fallback):
    assert _tiers({"currency": "QQQ"}, None, {"currency": "THB"})["currency"].value == "QQQ"


def test_a_failed_check_between_fields_replaces_neither(fallback):
    # the airline does not follow from the number's prefix: that does not say which of the two is wrong
    t = _tiers({"awb_number": GOOD_AWB, "carrier": "ALL NIPPON AIRWAYS"}, {"awb_number": GOOD_AWB, "carrier": "EMIRATES"})
    assert t["carrier"].value == "ALL NIPPON AIRWAYS" and t["awb_number"].value == GOOD_AWB


def test_a_replaced_value_confirms_no_other_field(fallback):
    """The carrier is approved when a valid AWB number confirms it - not when that number was itself taken from the second reader."""
    good = _tiers({"awb_number": GOOD_AWB, "carrier": "Emirates"}, {"awb_number": GOOD_AWB, "carrier": "Emirates"})
    assert good["carrier"].tier == "auto"
    bad = GOOD_AWB[:-1] + str((int(GOOD_AWB[-1]) + 1) % 10)  # fails the check digit
    t = _tiers({"awb_number": bad, "carrier": "Emirates"}, {"awb_number": GOOD_AWB, "carrier": "Emirates"})
    assert t["awb_number"].value == GOOD_AWB and t["awb_number"].tier == "review" and t["carrier"].tier != "auto"


def test_both_are_off_by_default():
    assert not config.TEXT_LAYER_FORMATTING and not config.SECOND_READER_FALLBACK
    assert _tiers({"currency": "QQQ"}, {"currency": "THB"})["currency"].value == "QQQ"
    assert _tiers({"shipper_name": "ACME TEST EXPORTS"}, None, {"shipper_name": "ACME TEST EXPORTS.,"}, _scan())["shipper_name"].value == "ACME TEST EXPORTS"
