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


# ------------------------------------------------------------------------------------------------ headings OCR missed, read again

from app.modules import page_pipeline  # noqa: E402
from app.modules.field_grounding import AWB_TOP_POSITION  # noqa: E402
from tests.layout_fixtures import GOOD_AWB  # noqa: E402


class _Reader:
    """A fake higher-resolution read of one area: returns `words` that fall inside the area, and remembers every area asked for."""

    def __init__(self, words):
        self.words, self.areas = words, []

    def __call__(self, area):
        self.areas.append(area)
        x0, y0, x1, y1 = area
        return [(t, b) for t, b in self.words if x0 <= b[0] and b[2] <= x1 and y0 <= b[1] and b[3] <= y1]


def test_a_heading_ocr_missed_is_found_on_the_reread_and_the_value_is_associated():
    layout = _layout(form(headings={"gross": None}))
    assert layout.associate("gross_weight", "250.0").reason == "label_not_found"
    reader = _Reader(line("Gross Weight", 0.21, 0.450))
    again = layout.reread({"gross_weight": "250.0"}, reader)
    assert reader.areas  # the area around the value was read again
    result = again.associate("gross_weight", "250.0")
    assert result.confirmed and result.label == "gross weight"


def test_the_reread_does_not_rescue_a_value_from_the_neighbouring_box():
    # The gross weight heading was missed and both readers copied the chargeable weight: once the heading is found again, the value is shown
    # to sit under the chargeable weight heading, not under its own.
    layout = _layout(form(headings={"gross": None}))
    again = layout.reread({"gross_weight": "300.0"}, _Reader(line("Gross Weight", 0.21, 0.450)))
    result = again.associate("gross_weight", "300.0")
    assert not result.confirmed and result.reason in {"value_in_another_field", "value_not_under_label"}


def test_the_reread_adds_heading_words_only_never_a_value():
    layout = _layout(form(headings={"gross": None}))
    reread_words = line("Gross Weight", 0.21, 0.450) + line("999.9", 0.22, 0.470)  # a different number read where the value is printed
    again = layout.reread({"gross_weight": "250.0"}, _Reader(reread_words))
    assert again.associate("gross_weight", "250.0").confirmed
    assert again.associate("gross_weight", "999.9").reason == "value_not_under_label"


def test_nothing_is_read_again_when_every_heading_was_found_or_the_value_is_not_on_the_page():
    reader = _Reader(line("Gross Weight", 0.21, 0.450))
    layout = _layout()
    assert layout.reread({"gross_weight": "250.0"}, reader) is layout and not reader.areas
    missing = _layout(form(headings={"gross": None}))
    assert missing.reread({"gross_weight": "123.4"}, reader) is missing and not reader.areas


def test_a_failing_reread_leaves_the_layout_as_it_was():
    layout = _layout(form(headings={"gross": None}))

    assert page_pipeline.reread_headings(layout, {"gross_weight": "250.0"}, b"not an image") is layout
    assert layout.associate("gross_weight", "250.0").reason == "label_not_found"


def test_an_hs_code_printed_as_one_word_is_a_heading():
    words = form() + line("HS-CODE:", 0.76, 0.520) + line("6109.10", 0.76, 0.536)
    assert _layout(words).associate("hs_code", "6109.10").confirmed


# ------------------------------------------------------------------------------------------------ the air waybill number with no heading

def _awb_page(left: str = GOOD_AWB, right: str | None = GOOD_AWB, y: float = 0.030):
    words = form(headings={"awb": None}, values={"awb_number": None}) + line(left, 0.06, y)
    return words + (line(right, 0.75, y) if right else [])


def test_an_awb_number_printed_top_left_and_top_right_with_no_heading_is_associated():
    result = _layout(_awb_page()).associate("awb_number", GOOD_AWB)
    assert result.confirmed and result.label == AWB_TOP_POSITION and len(result.value_boxes) == 2


def test_an_airport_code_between_prefix_and_serial_is_allowed_on_the_left():
    prefix, serial = GOOD_AWB.split("-")
    assert _layout(_awb_page(left=f"{prefix} BKK {serial}")).associate("awb_number", GOOD_AWB).confirmed


@pytest.mark.parametrize("page, value", [
    (lambda: _awb_page(right=None), GOOD_AWB),                                              # only one copy
    (lambda: _awb_page(left="176-06480752", right="176-06480752"), "176-06480752"),         # wrong check digit
    (lambda: _awb_page(y=0.300), GOOD_AWB),                                                 # not at the top of the form
    (lambda: _awb_page(left=f"{GOOD_AWB} 15", right=f"{GOOD_AWB} 15"), GOOD_AWB),           # more digits on the line
    (lambda: _awb_page(left=f"{GOOD_AWB} PAID", right=f"{GOOD_AWB} PAID"), GOOD_AWB),       # other words on the line
])
def test_the_awb_position_rule_refuses_everything_else(page, value):
    assert _layout(page()).associate("awb_number", value).reason == "label_not_found"


def test_the_awb_position_rule_is_only_for_the_awb_number():
    words = [w for w in _awb_page() if w[0] != "Total"] + line("750.00", 0.06, 0.010) + line("750.00", 0.75, 0.010)
    assert _layout(words).associate("total_charge", "750.00").reason == "label_not_found"


def test_a_matched_templates_box_still_vetoes_the_awb_position_rule():
    assert _layout(_awb_page()).associate("awb_number", GOOD_AWB, template_box=[0.70, 0.02, 0.95, 0.05]).confirmed
    assert _layout(_awb_page()).associate("awb_number", GOOD_AWB, template_box=[0.30, 0.40, 0.50, 0.50]).reason == "outside_template_box"


# ------------------------------------------------------------------------------------------------ captions OCR misread

def test_a_caption_misread_by_one_or_two_characters_is_still_found():
    words = form(headings={"gross": ("Gross Weighl", 0.21, 0.450), "chargeable": ("Chorgeabie Weight", 0.35, 0.450)})
    layout = _layout(words)
    assert layout.associate("gross_weight", "250.0").confirmed  # "Weighl": one character off a six-letter word
    assert layout.associate("chargeable_weight", "300.0").confirmed  # "Chorgeabie": two characters off a ten-letter word


def test_a_caption_three_characters_off_is_not_a_caption():
    words = form(headings={"chargeable": ("Chxrgxxble Weight", 0.35, 0.450)})
    assert _layout(words).associate("chargeable_weight", "300.0").reason == "label_not_found"


def test_short_caption_words_must_still_match_exactly():
    words = form(headings={"carrier": ("Issued bv", 0.55, 0.070)})  # "bv" for "by": a two-letter word is not allowed an edit
    assert _layout(words).associate("carrier", "Emirates").reason == "label_not_found"
    six = form(headings={"gross": ("Gross Wieght", 0.21, 0.450)})  # two edits (a swap) in a six-letter word: one is the limit
    assert _layout(six).associate("gross_weight", "250.0").reason == "label_not_found"


def test_a_value_under_a_misread_neighbouring_caption_is_still_held():
    # The chargeable weight caption is misread but still found; the gross weight caption is clean. Both readers copied the chargeable
    # weight into the gross weight: the value belongs to the misread neighbour, so the gross weight is not associated.
    words = form(headings={"chargeable": ("Chargeabie Weighl", 0.35, 0.450)})
    result = _layout(words).associate("gross_weight", "300.0")
    assert not result.confirmed and result.reason == "value_in_another_field"


def test_a_slash_caption_printed_as_one_word_is_found():
    words = form() + line("Requested Flight/Date", 0.30, 0.300) + line("EK123/14", 0.30, 0.316)
    assert _layout(words).associate("flight_date", "EK123/14").confirmed
    misread = form() + line("Requested FiighvDate", 0.30, 0.300) + line("EK123/14", 0.30, 0.316)  # as Tesseract read it on a scan
    assert _layout(misread).associate("flight_date", "EK123/14").confirmed


def test_values_are_never_matched_by_edit_distance():
    assert _layout().associate("gross_weight", "250.1").reason == "value_not_under_label"


# ------------------------------------------------------------------------------------------------ a caption printed over two lines

def _two_line_rate(charge_x: float, charge_y: float = 0.4625):
    # "Rate" on the caption row, "Charge" on the next line set to the right of it (as on an IATA form), the rest of the form as usual.
    return form(headings={"rate": ("Rate", 0.53, 0.450)}) + line("Charge", charge_x, charge_y)


def test_rate_over_an_offset_charge_is_one_caption():
    layout = _layout(_two_line_rate(0.592))  # starts past the usual next-line reach, still inside the column before "Total"
    result = layout.associate("rate_charge", "2.50")
    assert result.confirmed and result.label == "rate / charge"
    assert layout.associate("total_charge", "750.00").confirmed  # "Total" is found beside it again


def test_words_stacked_in_different_columns_are_not_joined():
    assert _layout(_two_line_rate(0.70)).associate("rate_charge", "2.50").reason == "label_not_found"  # "Charge" under "Total"'s column
    assert _layout(_two_line_rate(0.592, 0.480)).associate("rate_charge", "2.50").reason == "label_not_found"  # more than a line below


def test_a_value_under_the_wrong_two_line_caption_is_still_held():
    result = _layout(_two_line_rate(0.592)).associate("rate_charge", "750.00")  # the total, read as the rate by both readers
    assert not result.confirmed and result.reason == "value_in_another_field"
