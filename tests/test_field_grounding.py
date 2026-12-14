"""Field-aware grounding (app/modules/field_grounding.py): a value counts only under its own field's heading. Synthetic layouts only."""

import pytest

from app.modules.field_grounding import PageLayout
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import HEADINGS, VALUES, form, line


def _layout(words=None) -> PageLayout:
    return PageLayout(words if words is not None else form(), AIR_WAYBILL.fields)


@pytest.mark.parametrize("field_id", ["awb_number", "carrier", "shipper_name", "pieces_rcp", "gross_weight", "chargeable_weight",
                                      "rate_charge", "total_charge", "nature_of_goods", "total_prepaid"])
def test_a_value_under_its_own_heading_is_associated(field_id):
    result = _layout().associate(field_id, VALUES[field_id][0])
    assert result.confirmed, result.reason
    assert result.value_boxes and result.label_box and result.label


def test_a_multiline_value_is_associated_across_its_lines():
    value = f"{VALUES['shipper_address'][0]} {VALUES['shipper_address_2'][0]}"
    result = _layout().associate("shipper_address", value)
    assert result.confirmed, result.reason
    assert len(result.value_boxes) == 2


def test_a_short_digit_value_must_match_a_whole_word():
    assert not _layout().associate("pieces_rcp", "1").confirmed
    assert not _layout().associate("gross_weight", "2500").confirmed  # the decimal point is part of the value


def test_a_caption_at_the_foot_of_the_form_names_the_words_above_it():
    words = form() + line("14 MAR 2026", 0.45, 0.920) + line("Executed on (date)", 0.45, 0.936)
    assert _layout(words).associate("executed_date", "14 MAR 2026").confirmed


def test_total_alone_counts_only_beside_the_rate_column():
    words = form(headings={"total": None}) + line("Total", 0.40, 0.700) + line("750.00", 0.40, 0.716)
    assert _layout(words).associate("total_charge", "750.00").reason == "label_not_found"


def test_the_decision_is_recorded_with_its_coordinates():
    record = _layout().associate("gross_weight", "250.0").record()
    assert record["status"] == "confirmed" and record["reason"] is None and record["label"] == "gross weight"
    x0, y0, x1, y1 = record["value_boxes"][0]
    assert x0 == pytest.approx(HEADINGS["gross"][1] + 0.01) and y0 == pytest.approx(0.470) and x1 > x0 and y1 > y0
