"""The shared approval policy (app/modules/eligibility.py) on both extraction paths. Synthetic layouts only."""

import pytest

from app.modules import eligibility
from app.modules.field_extraction import FieldExtractionResult
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_tiers import tier_fields
from app.modules.validation import validate_fields
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import GOOD_AWB, form, page_string


def _layout(words=None) -> PageLayout:
    return PageLayout(words if words is not None else form(), AIR_WAYBILL.fields)


def _tiers(primary: dict, words=None, others: dict | None = None, boxes=None):
    """Both readers give `primary` unless `others` says otherwise; the page text is the page's own words."""
    words = words if words is not None else form()
    return tier_fields(
        AIR_WAYBILL, {fid: (v, v) for fid, v in primary.items()}, "p1", {"p2": dict(primary)} if others is None else others,
        PageText(layer="", ocr=page_string(words)), _layout(words), boxes,
    )


def _template_read(values: dict[str, str]):
    """The template path's validated read of a page, as confident as Tesseract gets."""
    extractions = {
        f.id: FieldExtractionResult(field_id=f.id, raw_text=values.get(f.id, ""), word_confidences=[], aggregate_confidence=99.0, psm_used=7)
        for f in AIR_WAYBILL.fields
    }
    return validate_fields(AIR_WAYBILL, extractions)


def test_both_readers_agreeing_on_another_fields_value_is_not_approved():
    t = _tiers({"gross_weight": "750.00"})["gross_weight"]  # the total charge, read as the gross weight by both
    assert t.grounded and t.agreed is True  # on the page and agreed: the old rule approved this
    assert t.field_associated is False and t.tier == "spot_check" and "value_in_another_field" in t.reasons


def test_exchanged_gross_and_chargeable_weights_are_both_held():
    tiers = _tiers({"gross_weight": "300.0", "chargeable_weight": "250.0"})
    for fid in ("gross_weight", "chargeable_weight"):
        assert tiers[fid].grounded and tiers[fid].tier == "spot_check" and tiers[fid].field_associated is False
    right = _tiers({"gross_weight": "250.0", "chargeable_weight": "300.0"})
    assert right["gross_weight"].tier == "auto" and right["chargeable_weight"].tier == "auto"


def test_the_same_number_in_several_fields_is_associated_only_where_it_is_printed():
    both = form(values={"gross_weight": ("300.0", 0.22, 0.470)})
    tiers = _tiers({"gross_weight": "300.0", "chargeable_weight": "300.0"}, both)
    assert tiers["gross_weight"].tier == "auto" and tiers["chargeable_weight"].tier == "auto"
    only_chargeable = form(values={"gross_weight": None})
    assert _tiers({"gross_weight": "300.0"}, only_chargeable)["gross_weight"].tier == "spot_check"


def test_a_heading_that_cannot_be_located_holds_the_field():
    words = form(headings={"gross": None})
    t = _tiers({"gross_weight": "250.0"}, words)["gross_weight"]
    assert t.grounded and t.tier == "spot_check" and "field_label_not_found" in t.reasons
    assert t.association.status == "failed" and t.association.reason == "label_not_found"


def test_a_neighbour_whose_heading_is_unreadable_does_not_give_its_value_away():
    words = form(headings={"chargeable": None})
    assert _tiers({"gross_weight": "300.0"}, words)["gross_weight"].tier == "spot_check"


def test_a_value_two_headings_claim_is_ambiguous():
    # "Total Prepaid:" printed on the same line as the chargeable weight, at a distance that says neither which.
    words = form(values={"chargeable_weight": ("300.0", 0.46, 0.470)}, headings={"total_prepaid": ("Total Prepaid", 0.31, 0.470)})
    t = _tiers({"chargeable_weight": "300.0"}, words)["chargeable_weight"]
    assert t.tier == "spot_check" and t.field_associated is False
    assert {"ambiguous_field_position", "value_in_another_field"} & set(t.reasons)


def test_an_agreed_free_text_value_under_its_own_heading_is_approved_without_a_validator():
    t = _tiers({"shipper_name": "ACME TEST EXPORTS", "nature_of_goods": "SPARE PARTS"})
    for fid in ("shipper_name", "nature_of_goods"):
        assert eligibility.risk_level(_field(fid)) == "free_text"
        assert t[fid].grounded and t[fid].agreed and t[fid].field_associated and t[fid].tier == "auto", t[fid].reasons


def test_a_free_text_value_from_the_neighbouring_box_is_held():
    # Both readers put the goods description into the shipper's name: it is on the page and they agree, but it is under another heading.
    t = _tiers({"shipper_name": "SPARE PARTS"})["shipper_name"]
    assert t.grounded and t.agreed is True and t.field_associated is False and t.tier == "spot_check"
    assert "value_in_another_field" in t.reasons and "no_validator" in t.reasons


def test_free_text_is_held_when_another_reader_read_something_else():
    others = {"p2": {"shipper_name": "ACME TEST EXPORTS"}, "p3": {"shipper_name": "ACME TEST EXPORT CO"}}
    t = _tiers({"shipper_name": "ACME TEST EXPORTS"}, others=others)["shipper_name"]
    assert t.agreed is True and t.tier == "spot_check" and t.reasons == ["no_validator"]


def test_free_text_from_one_reader_is_never_approved():
    t = _tiers({"shipper_name": "ACME TEST EXPORTS"}, others={})["shipper_name"]
    assert t.tier == "spot_check" and {"single_reader", "no_validator"} <= set(t.reasons)


def test_free_text_without_its_heading_is_held():
    t = _tiers({"shipper_name": "ACME TEST EXPORTS"}, form(headings={"shipper": None}))["shipper_name"]
    assert t.tier == "spot_check" and {"field_label_not_found", "no_validator"} <= set(t.reasons)


def _field(field_id):
    return next(f for f in AIR_WAYBILL.fields if f.id == field_id)


@pytest.mark.parametrize("field_id", sorted(f.id for f in AIR_WAYBILL.fields if f.risk == "critical"))
def test_a_critical_field_never_goes_without_a_validator(field_id):
    from app.modules.field_grounding import Association
    reasons = eligibility.blockers(
        value="X1", rule_findings=[], agreed=True, second_reader=True, grounded=True, association=Association("confirmed"),
        validator=False, risk=eligibility.risk_level(_field(field_id)), unanimous=True,
    )
    assert reasons == ["no_validator"]


def test_a_free_text_field_with_a_passed_cross_field_check_can_be_approved():
    tiers = _tiers({"awb_number": GOOD_AWB, "carrier": "Emirates"})  # the airline follows from the number's prefix
    assert tiers["carrier"].tier == "auto" and tiers["awb_number"].tier == "auto"
    assert _tiers({"carrier": "Emirates"})["carrier"].tier == "spot_check"  # no number: the check could not run


def test_one_reader_is_never_enough():
    t = _tiers({"gross_weight": "250.0"}, others={})["gross_weight"]
    assert t.field_associated and t.tier == "spot_check" and "single_reader" in t.reasons


def test_without_the_pages_words_nothing_is_approved():
    primary = {"gross_weight": ("250.0", "250.0")}
    t = tier_fields(AIR_WAYBILL, primary, "p1", {"p2": {"gross_weight": "250.0"}}, PageText(layer="", ocr="250.0"))["gross_weight"]
    assert t.tier == "spot_check" and t.field_associated is None and "association_not_checked" in t.reasons


def test_a_matched_templates_box_vetoes_a_value_found_elsewhere():
    inside, outside = [0.20, 0.46, 0.33, 0.50], [0.20, 0.55, 0.33, 0.59]
    assert _tiers({"gross_weight": "250.0"}, boxes={"gross_weight": inside})["gross_weight"].tier == "auto"
    t = _tiers({"gross_weight": "250.0"}, boxes={"gross_weight": outside})["gross_weight"]
    assert t.tier == "spot_check" and "outside_template_box" in t.reasons


def test_the_template_path_never_approves_a_read_no_second_reader_confirmed():
    summary = _template_read({"awb_number": GOOD_AWB, "gross_weight": "250.0", "shipper_name": "ACME TEST EXPORTS"})
    assert summary.accepted["awb_number"].approval_tier == "auto"  # Module 7 alone would have approved it
    blocked = eligibility.cap_single_read(AIR_WAYBILL, summary)
    assert all(r.approval_tier != "auto" for r in summary.accepted.values())
    assert "single_reader" in summary.accepted["awb_number"].reasons
    assert all(blocked[fid] for fid in summary.accepted)  # nothing is left that trust.py could promote
    assert "no_validator" in blocked["shipper_name"]


@pytest.mark.parametrize("field_id", sorted(f.id for f in AIR_WAYBILL.fields if f.free_text))
def test_no_free_text_field_is_validated_by_its_character_class(field_id):
    field = next(f for f in AIR_WAYBILL.fields if f.id == field_id)
    # The airports are judged by the airport list (validator type iata_airport), not by their format rule.
    assert eligibility.has_suitable_validator(field, frozenset()) == (field.validator is not None)
    assert field.validator in (None, "iata_airport")


def test_a_check_that_relies_on_a_field_that_failed_its_own_rule_confirms_nothing():
    summary = _template_read({"awb_number": "176-14247731", "carrier": "Emirates"})  # wrong check digit, same airline prefix
    findings = {fid: r.reasons for fid, r in summary.flagged.items()}
    assert "carrier" not in eligibility.confirmed_by_checks(summary.checks, findings)


def test_an_awb_number_with_no_heading_is_approved_only_through_the_strict_top_position_rule():
    from tests.layout_fixtures import line
    no_heading = form(headings={"awb": None}, values={"awb_number": None})
    standard = no_heading + line(GOOD_AWB, 0.06, 0.030) + line(GOOD_AWB, 0.75, 0.030)
    t = _tiers({"awb_number": GOOD_AWB}, standard)["awb_number"]
    assert t.tier == "auto" and t.field_associated, t.reasons
    once = no_heading + line(GOOD_AWB, 0.06, 0.030)  # printed once: the rule does not apply, the field is held
    t = _tiers({"awb_number": GOOD_AWB}, once)["awb_number"]
    assert t.tier == "spot_check" and "field_label_not_found" in t.reasons
    t = _tiers({"awb_number": GOOD_AWB}, standard, others={})["awb_number"]  # one reader: still never auto
    assert t.tier == "spot_check" and "single_reader" in t.reasons
