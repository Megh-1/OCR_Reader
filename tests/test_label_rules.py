"""docs/label-rules.md: what a field holds when the form prints more than one thing that could be meant. Made-up values only."""

import pytest

from app import config
from app.models.text_layer import TextLayer, TextWord
from app.modules import field_extraction, label_rules as lr, page_pipeline, page_reader as pr
from app.modules.field_extraction import extract_fields_from_text_layer
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_tiers import tier_fields
from app.modules.validation import validate_fields
from app.modules.field_extraction import FieldExtractionResult
from scripts.seed_templates import AIR_WAYBILL
from scripts.waybill_forms import AIR_WAYBILL_BKK
from tests.layout_fixtures import form, page_string


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setattr(config, "LABEL_RULES", True)


@pytest.mark.parametrize("value, goods, expected", [
    ("1234.56 7890.12", "", "1234.56, 7890.12"),
    ("1234.56", "WIDGETS HS CODE 1234.56 GADGETS H.S.CODE : 789012", "1234.56, 789012"),
    ("789012", "WIDGETS HS CODE 1234.56 GADGETS HS CODE 789012", "1234.56, 789012"),  # printed order, whichever the reader gave
    ("123456", "WIDGETS HS CODE:123456 JOB 1 HS-CODE: 123456", "123456"),  # printed twice, one code
    ("", "WIDGETS HS CODE 123456", "123456"),
    ("", "WIDGETS", ""),
    ("12A456", "HS CODE 123456", "12A456"),  # not a list of codes: left for the validator
    ("123456", "BATCH NO 999999 TEL 12345678", "123456"),  # only a marked number is a code
])
def test_every_tariff_code_once_in_printed_order(value, goods, expected):
    assert lr.hs_codes(value, goods) == expected


@pytest.mark.parametrize("value, expected", [
    ("XY848/30 XY112/31", "XY848/30"), ("X4 0507 01/02/2025", "X4 0507 01/02/2025"), ("XY181/30", "XY181/30"), ("XY195/30JAN", "XY195/30JAN"),
    ("XY184 /31 X4369/01", "XY184 /31"), ("01/02/2025", "01/02/2025"), ("", ""),
])
def test_the_first_leg_only(value, expected):
    assert lr.first_flight(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("EK", "EK"), ("ek", "EK"), ("Emirates", "EK"), ("AIR FRANCE", "AF"), ("NH806/30", "NH"), ("G9 817", "G9"), ("NOT A LISTED AIRLINE", "NOT A LISTED AIRLINE"), ("", ""),
])
def test_the_carrier_is_its_two_character_code(value, expected):
    assert lr.airline_code(value) == expected


def test_quotes_are_straight_spaces_single_and_every_other_character_is_kept(on):
    out = lr.apply(AIR_WAYBILL, {"accounting_information": "\u201cFREIGHT  PREPAID\u201d\nNOTIFY:", "shipper_name": "ACME\u2019S PVT. LTD.,"})
    assert out == {"accounting_information": '"FREIGHT PREPAID" NOTIFY:', "shipper_name": "ACME'S PVT. LTD.,"}
    assert lr.apply(AIR_WAYBILL, out) == out


def test_off_nothing_changes():
    values = {"hs_code": "1234.56 7890.12", "accounting_information": "\u201cA  B\u201d", "first_carrier_code": "EMIRATES"}
    assert lr.apply(AIR_WAYBILL, values) == values and lr.items(AIR_WAYBILL, "hs_code", "123456, 789012") == ["123456, 789012"]


def _cell(template, lines, x, y0, step=0.0105):
    """Text-layer words of a goods cell, one entry per printed line."""
    words = []
    for n, text in enumerate(lines):
        cx = x
        for token in text.split():
            words.append(TextWord(token, (cx, y0 + n * step, cx + 0.006 * len(token), y0 + n * step + 0.008)))
            cx += 0.006 * len(token) + 0.004
    return TextLayer(words=tuple(words))


@pytest.mark.parametrize("assign", ["crop", "grow_digital"])
def test_a_whole_goods_cell_gives_all_its_text_and_every_code(on, monkeypatch, assign):
    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", assign)
    monkeypatch.setattr(field_extraction, "get_template_version", lambda *a: AIR_WAYBILL_BKK)
    layer = _cell(AIR_WAYBILL_BKK, ["WIDGETS", "HS CODE 1234.56", "GADGETS", "HS CODE 7890.12", "DIMS 10x20x30/1"], 0.71, 0.420)
    out = extract_fields_from_text_layer("t", 1, layer)
    assert out["nature_of_goods"].raw_text == "WIDGETS HS CODE 1234.56 GADGETS HS CODE 7890.12 DIMS 10x20x30/1"
    assert out["hs_code"].raw_text == "1234.56, 7890.12" and out["hs_code"].aggregate_confidence == 100.0


def test_a_cell_split_over_several_boxes_is_read_whole(on, monkeypatch):
    """air_waybill has a box for the description, one for the code and one for the invoice: the cell's text is all its lines."""
    monkeypatch.setattr(field_extraction, "get_template_version", lambda *a: AIR_WAYBILL)
    layer = _cell(AIR_WAYBILL, ["PARTS OF WIDGETS", "", "HS CODE: 123456", "INV: AB/1/24", "", "DIM IN CMS:", "1 X 2 X 3"], 0.712, 0.500, 0.0125)
    out = extract_fields_from_text_layer("t", 1, layer)
    assert out["nature_of_goods"].raw_text == "PARTS OF WIDGETS HS CODE: 123456 INV: AB/1/24 DIM IN CMS: 1 X 2 X 3"
    assert out["hs_code"].raw_text == "123456"


def test_each_code_of_a_list_is_judged_by_the_fields_rules(on):
    def flagged(value):
        ex = {f.id: FieldExtractionResult(f.id, value if f.id == "hs_code" else "", [], 100.0, 0, "page") for f in AIR_WAYBILL.fields}
        r = validate_fields(AIR_WAYBILL, ex).flagged.get("hs_code")
        return r.reasons if r else []
    assert flagged("123456, 7890.12") == [] and flagged("123456, 12") == ["hs_code_invalid"]


def test_two_readers_agree_once_both_follow_the_rules(on):
    words = form()
    primary = {"hs_code": "1234.56 7890.12", "first_carrier_code": "EK"}
    second = {"hs_code": "1234.56, 7890.12", "first_carrier_code": "EMIRATES"}
    t = tier_fields(AIR_WAYBILL, {k: (v, v) for k, v in primary.items()}, "a", {"b": second}, PageText(layer=page_string(words) + " 1234.56 7890.12", ocr=""),
                    PageLayout(words, AIR_WAYBILL.fields))
    assert t["hs_code"].value == "1234.56, 7890.12" and t["hs_code"].agreed and t["hs_code"].grounded
    assert t["first_carrier_code"].value == "EK" and t["first_carrier_code"].agreed


def test_the_page_engines_are_asked_for_what_the_rules_say(on):
    class _T:
        template_id, hints, fields = "air_waybill", AIR_WAYBILL.hints, AIR_WAYBILL.fields
    reader = page_pipeline.reader_fields(_T, _T)
    prompt = pr.build_prompt(reader=reader, sharper=True)
    assert "all the text printed in the 'Nature and Quantity of Goods" in prompt and "every harmonised-system tariff code" in prompt
    assert "the first leg only" in prompt and "without a tariff code" not in prompt
    assert reader.ids == pr.AWB_READER.ids


def _hs(primary_goods, template_goods=None, template_codes="", page="1234.56 7890.12"):
    from types import SimpleNamespace
    words = [w for w in form()]
    from tests.layout_fixtures import line
    words += line("HS CODE 1234.56", 0.76, 0.520) + line("HS CODE 7890.12", 0.76, 0.540)
    scan = SimpleNamespace(layer=SimpleNamespace(source="text_layer"), assignments={}, anchors_passed=True, aligned=True, registered=frozenset(), contested=lambda f: False)
    both = {"hs_code": "1234.56, 7890.12"}
    others = {"b": both} if template_goods is None else {"b": both, "template_text_layer": {"nature_of_goods": template_goods, "hs_code": template_codes}}
    primary = {"hs_code": "1234.56", "nature_of_goods": primary_goods}
    return tier_fields(AIR_WAYBILL, {k: (v, v) for k, v in primary.items()}, "a", others, PageText(layer=page_string(words), ocr=""), PageLayout(words, AIR_WAYBILL.fields),
                       scan=scan if template_goods is not None else None, template_reader="template_text_layer" if template_goods is not None else None)["hs_code"]


def test_a_list_put_together_by_a_rule_is_never_auto(on):
    t = _hs("WIDGETS HS CODE 1234.56 GADGETS HS CODE 7890.12")
    assert t.value == "1234.56, 7890.12" and t.agreed and t.tier != "auto"


def test_a_list_the_reader_gave_itself_can_be_approved(on):
    from tests.layout_fixtures import line
    words = form() + line("HS CODE 1234.56", 0.76, 0.520) + line("HS CODE 7890.12", 0.76, 0.540)
    v = {"hs_code": "1234.56, 7890.12"}
    t = tier_fields(AIR_WAYBILL, {k: (x, x) for k, x in v.items()}, "a", {"b": v}, PageText(layer=page_string(words), ocr=""), PageLayout(words, AIR_WAYBILL.fields))["hs_code"]
    assert "completed_by_label_rule" not in t.reasons and t.grounded and t.agreed


def test_the_printed_goods_text_completes_the_list_on_a_text_layer_page(on):
    t = _hs("WIDGETS", "WIDGETS HS CODE 1234.56 GADGETS HS CODE 7890.12", "1234.56, 7890.12")
    assert t.value == "1234.56, 7890.12" and t.tier != "auto"
    assert _hs("WIDGETS", "OTHER GOODS HS CODE 7890.12", "7890.12").value == "1234.56"  # does not hold the reader's own code: left alone
