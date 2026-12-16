"""The template scan (app/modules/box_assign.py): seed, growth along the line and down, exclusivity, captions and ruled cells. Synthetic
pages only."""

from app.models.text_layer import TextLayer, TextWord
from app.modules import box_assign, page_layer
from app.schemas.template import TemplateField

CW, H = 0.0075, 0.010


def _line(text: str, x: float, y: float) -> list[TextWord]:
    out = []
    for token in text.split():
        out.append(TextWord(token, (x, y, x + CW * len(token), y + H)))
        x += CW * len(token) + 0.005
    return out


def _field(fid: str, bbox, label: str = "", multiline: bool = False) -> TemplateField:
    return TemplateField(id=fid, label=label or fid.replace("_", " ").title(), bbox=tuple(bbox), data_type="string",
                         confidence_floor=0.6, multiline=multiline)


def _assign(words, fields, rulings=()):
    layer = page_layer.build(None, TextLayer(words=tuple(words), rulings=tuple(rulings)), image_rulings=False)
    return box_assign.assign(layer, fields)


def test_a_value_overflowing_its_box_to_the_right_is_read_whole():
    words = _line("ACME TEST EXPORTS LIMITED", 0.10, 0.20)
    a = _assign(words, [_field("shipper_name", (0.09, 0.19, 0.15, 0.215))])["shipper_name"]
    assert a.value == "ACME TEST EXPORTS LIMITED" and "overflow_right" in a.flags


def test_a_three_line_address_overflowing_down_is_followed_for_a_multiline_field():
    words = _line("99 HARBOUR ROAD", 0.10, 0.20) + _line("TESTCITY NOWHERE", 0.10, 0.214) + _line("12345 TESTLAND", 0.10, 0.228)
    a = _assign(words, [_field("shipper_address", (0.09, 0.19, 0.30, 0.212), multiline=True)])["shipper_address"]
    assert a.value == "99 HARBOUR ROAD TESTCITY NOWHERE 12345 TESTLAND" and "overflow_down" in a.flags
    single = _assign(words, [_field("shipper_address", (0.09, 0.19, 0.30, 0.212))])["shipper_address"]
    assert single.value == "99 HARBOUR ROAD"  # not multiline: only along its line


def test_two_adjacent_boxes_whose_text_touches_do_not_steal_from_each_other():
    words = _line("1835", 0.20, 0.47) + [TextWord("2900", (0.20 + 4 * CW + 0.004, 0.47, 0.20 + 8 * CW + 0.004, 0.48))]
    split = 0.20 + 4 * CW + 0.002
    out = _assign(words, [_field("gross_weight", (0.18, 0.46, split, 0.485)), _field("chargeable_weight", (split, 0.46, 0.30, 0.485))])
    assert out["gross_weight"].value == "1835" and out["chargeable_weight"].value == "2900"


def test_a_value_entirely_outside_its_box_is_not_taken():
    words = _line("ACME TEST EXPORTS", 0.50, 0.20)
    a = _assign(words, [_field("shipper_name", (0.09, 0.19, 0.30, 0.215))])["shipper_name"]
    assert a.value == "" and a.grown_box is None


def test_a_word_two_boxes_contain_goes_to_neither_and_both_are_contested():
    words = _line("SHARED", 0.20, 0.30)
    out = _assign(words, [_field("carrier", (0.18, 0.29, 0.30, 0.315)), _field("agent_name", (0.19, 0.29, 0.31, 0.315))])
    for fid in ("carrier", "agent_name"):
        assert out[fid].value == "" and "contested" in out[fid].flags


def test_a_box_drawn_over_its_caption_leaves_the_caption_out():
    words = _line("Gross Weight", 0.20, 0.450) + _line("1835", 0.20, 0.466)
    a = _assign(words, [_field("gross_weight", (0.19, 0.44, 0.30, 0.48), label="Gross Weight")])["gross_weight"]
    assert a.value == "1835"


def test_a_ruled_cell_stops_growth_at_its_border():
    words = _line("ACME TEST EXPORTS", 0.10, 0.20) + _line("NEXTCELL", 0.10 + 18 * CW + 0.012, 0.20)
    border_x = 0.10 + 17 * CW + 0.012
    rulings = [("v", 0.08, 0.18, 0.08, 0.24), ("v", border_x, 0.18, border_x, 0.24), ("h", 0.08, 0.18, 0.40, 0.18), ("h", 0.08, 0.24, 0.40, 0.24)]
    a = _assign(words, [_field("shipper_name", (0.09, 0.19, 0.15, 0.215))], rulings)["shipper_name"]
    assert a.value == "ACME TEST EXPORTS" and "cell_bounded" in a.flags


def test_growth_stops_at_a_wide_gap_and_at_the_page_reach():
    words = _line("ACME TEST", 0.10, 0.20) + _line("FARAWAY", 0.40, 0.20)
    a = _assign(words, [_field("shipper_name", (0.09, 0.19, 0.13, 0.215))])["shipper_name"]
    assert a.value == "ACME TEST"


def test_growth_stops_at_a_printed_caption():
    words = _line("1835 Rate Class", 0.20, 0.47)
    # the template also has a Rate Class field, so its caption is known; that field's own box is elsewhere
    a = _assign(words, [_field("gross_weight", (0.19, 0.46, 0.235, 0.485)), _field("rate_class", (0.60, 0.46, 0.65, 0.485))])["gross_weight"]
    assert a.value == "1835"


def test_derived_fields_are_left_to_the_field_options():
    words = _line("SPARE PARTS HS CODE: 610910", 0.10, 0.50)
    fields = [_field("nature_of_goods", (0.09, 0.49, 0.40, 0.515)),
              TemplateField(id="hs_code", label="HS Code", bbox=(0.09, 0.49, 0.40, 0.515), data_type="string", confidence_floor=0.6,
                            from_field="nature_of_goods", extract_pattern=r"HS CODE:\s*(\d+)")]
    out = _assign(words, fields)
    assert set(out) == {"nature_of_goods"}


def test_a_ruled_rectangle_far_larger_than_the_box_is_not_its_cell():
    box = (0.10, 0.20, 0.20, 0.22)
    assert box_assign.plausible_cell((0.08, 0.18, 0.25, 0.24), box) == (0.08, 0.18, 0.25, 0.24)
    assert box_assign.plausible_cell((0.08, 0.18, 0.60, 0.24), box) is None  # half the page wide
    assert box_assign.plausible_cell((0.08, 0.10, 0.25, 0.70), box) is None  # far above and below
    assert box_assign.plausible_cell(None, box) is None
