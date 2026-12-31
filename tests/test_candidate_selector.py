"""CANDIDATE_SELECTOR (V14 Day 2): app/modules/candidate_selector.py and its use in page_tiers.tier_fields. Synthetic values only."""

from types import SimpleNamespace

import pytest

from app import config
from app.modules import candidate_selector, read_trace
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_tiers import tier_fields
from scripts import trace_report
from scripts.dev_diagnostics import FIELDS
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import form, page_string
from tests.test_read_trace import _labels, _record, _status


def _tiers(primary, others=None, *, template=AIR_WAYBILL, words=None, scan=None, template_read=None, layout=True):
    """`others`: {page engine: values}; `template_read`: the matched template's box text, a crop reader (evidence, never a candidate)."""
    others = {name: dict(v) for name, v in (others or {}).items()}
    page_engines = list(others)
    if template_read is not None:
        others["template_text_layer"] = template_read
    words = form() if words is None else words
    return tier_fields(template, {k: (v, v) for k, v in primary.items()}, "qwen", others, PageText(layer=page_string(words), ocr=""),
                       PageLayout(words, template.fields) if layout else None, scan=scan,
                       template_reader="template_text_layer" if template_read is not None else None, page_engines=page_engines)


@pytest.fixture()
def recorded(monkeypatch):
    """The selector's trace hook, captured without a trace directory."""
    seen = []
    monkeypatch.setattr(read_trace, "selection", lambda selections: seen.append(selections))
    return seen


def _mode(monkeypatch, mode):
    monkeypatch.setattr(config, "CANDIDATE_SELECTOR", mode)


# 260.0 passes the weight rule but is not on the page; the form prints 250.0 under "Gross Weight".
WRONG_BUT_VALID = {"gross_weight": "260.0", "awb_number": "176-06480751"}
SECOND = {"gross_weight": "250.0", "awb_number": "176-06480751"}


def _as_dicts(tiers):
    return {fid: vars(t) for fid, t in tiers.items()}


# --------------------------------------------------------------------------------------------------------- switch and shadow

def test_off_by_default_and_off_changes_nothing(recorded):
    assert config.CANDIDATE_SELECTOR == "off"
    t = _tiers(WRONG_BUT_VALID, {"glm": SECOND})["gross_weight"]
    assert t.value == "260.0" and recorded == []


@pytest.mark.parametrize("primary, glm", [
    (WRONG_BUT_VALID, SECOND),  # the selector would change it
    (SECOND, WRONG_BUT_VALID),  # the primary is supported
    ({"gross_weight": "250.0"}, {"gross_weight": ""}),  # an explicit blank vote
    ({"gross_weight": ""}, SECOND),  # a blank primary it would fill
])
def test_shadow_gives_exactly_the_tiers_and_values_of_off(monkeypatch, recorded, primary, glm):
    off = _as_dicts(_tiers(primary, {"glm": glm}))
    _mode(monkeypatch, "shadow")
    assert _as_dicts(_tiers(primary, {"glm": glm})) == off
    assert len(recorded) == 1  # but the choice is recorded


def test_shadow_records_the_choice_with_its_candidates_and_evidence(monkeypatch, recorded):
    _mode(monkeypatch, "shadow")
    _tiers(WRONG_BUT_VALID, {"glm": SECOND})
    s = recorded[0]["gross_weight"]
    assert (s.value, s.engine, s.reason, s.primary) == ("250.0", "glm", "only_supported", "260.0")
    by_value = {c.value: c for c in s.candidates}
    assert by_value["260.0"].engines == ("qwen",) and by_value["260.0"].rule and not by_value["260.0"].grounded
    assert by_value["250.0"].supported


def test_an_unknown_mode_is_refused(monkeypatch):
    import importlib

    monkeypatch.setenv("CANDIDATE_SELECTOR", "always")
    with pytest.raises(ValueError, match="CANDIDATE_SELECTOR"):
        importlib.reload(config)
    monkeypatch.setenv("CANDIDATE_SELECTOR", "off")
    importlib.reload(config)


# ------------------------------------------------------------------------------------------------------------------ on

def test_on_keeps_the_supported_value_and_always_sends_it_to_review(monkeypatch):
    _mode(monkeypatch, "on")
    t = _tiers(WRONG_BUT_VALID, {"glm": SECOND}, template_read=SECOND, scan=SimpleNamespace(
        layer=SimpleNamespace(source="ocr"), assignments={}, anchors_passed=True, aligned=True, registered=frozenset(), contested=lambda f: False))
    g = t["gross_weight"]
    assert g.value == "250.0" and g.tier == "review" and "candidate_selected" in g.reasons and g.agreed is False
    assert g.engines[0] == "glm"
    assert t["awb_number"].value == "176-06480751"  # an unchanged field is unaffected


def test_on_never_makes_anything_auto(monkeypatch):
    cases = [(WRONG_BUT_VALID, {"glm": SECOND}), ({"gross_weight": ""}, {"glm": SECOND}), (SECOND, {"glm": WRONG_BUT_VALID})]
    autos_off = [{f for f, t in _tiers(p, o).items() if t.tier == "auto"} for p, o in cases]
    _mode(monkeypatch, "on")
    autos_on = [{f for f, t in _tiers(p, o).items() if t.tier == "auto"} for p, o in cases]
    assert all(on <= off for on, off in zip(autos_on, autos_off))


@pytest.mark.parametrize("primary, glm, reason", [
    (SECOND, WRONG_BUT_VALID, "primary_supported"),  # a supported primary is never replaced
    ({"gross_weight": "250.0"}, {"gross_weight": ""}, "single_candidate"),  # a blank vote never erases a printed value
    ({"gross_weight": "250.0"}, {}, "single_candidate"),  # nor does a missing key
    ({"gross_weight": "260.0"}, {"gross_weight": "270.0"}, "none_supported"),  # neither is on the page
    ({"gross_weight": "25O.0"}, {"gross_weight": "26O.0"}, "none_supported"),  # neither passes the rule
])
def test_on_leaves_the_primary_value_otherwise(monkeypatch, recorded, primary, glm, reason):
    _mode(monkeypatch, "on")
    assert _tiers(primary, {"glm": glm})["gross_weight"].value == primary["gross_weight"]
    assert recorded[0]["gross_weight"].reason == reason


def test_a_value_printed_under_another_heading_is_not_supported(monkeypatch, recorded):
    # 300.0 is on the page and passes the weight rule, but under "Chargeable Weight": own-field evidence only.
    _mode(monkeypatch, "on")
    assert _tiers({"gross_weight": "260.0"}, {"glm": {"gross_weight": "300.0"}})["gross_weight"].value == "260.0"
    assert recorded[0]["gross_weight"].reason == "none_supported"


def test_a_blank_primary_is_filled_only_by_a_supported_value_and_for_review(monkeypatch):
    _mode(monkeypatch, "on")
    g = _tiers({"gross_weight": ""}, {"glm": SECOND})["gross_weight"]
    assert g.value == "250.0" and g.tier == "review"
    assert _tiers({"gross_weight": ""}, {"glm": {"gross_weight": "260.0"}})["gross_weight"].value == ""


def test_only_other_page_engines_are_candidates_not_the_template_read(monkeypatch, recorded):
    _mode(monkeypatch, "on")
    assert _tiers(WRONG_BUT_VALID, template_read=SECOND)["gross_weight"].value == "260.0"
    assert recorded[0]["gross_weight"].reason == "single_candidate"


def test_on_keeps_a_cross_check_finding_that_the_selected_value_would_clear(monkeypatch):
    # The fallback takes the weight, so the total check fails on the primary's rate and holds the total back. The selector then
    # replaces the rate: with it the check passes, but that must not release the total.
    monkeypatch.setattr(config, "SECOND_READER_FALLBACK", True)
    primary = {"chargeable_weight": "30O.0", "rate_charge": "2.60", "total_charge": "750.00", "rate_class": "Q"}
    glm = {"chargeable_weight": "300.0", "rate_charge": "2.50", "total_charge": "750.00", "rate_class": "Q"}
    off = _tiers(primary, {"glm": glm})["total_charge"]
    _mode(monkeypatch, "on")
    on = _tiers(primary, {"glm": glm})
    assert on["rate_charge"].value == "2.50" and off.tier == "review"
    assert on["total_charge"].tier == "review" and set(off.reasons) <= set(on["total_charge"].reasons)


def test_the_template_text_override_keeps_the_selected_reason(monkeypatch):
    _mode(monkeypatch, "on")
    scan = _box_scan(layer=SimpleNamespace(source="text_layer"))
    g = _tiers(WRONG_BUT_VALID, {"glm": SECOND}, scan=scan, template_read={"gross_weight": "270.0"})["gross_weight"]
    assert g.value == "270.0" and g.tier == "review"
    assert {"candidate_selected", "template_text_disagrees"} <= set(g.reasons)


# ------------------------------------------------------------------------------------------------- scope and template match

def test_a_selected_field_scope_is_all_the_selector_sees(monkeypatch, recorded):
    one = AIR_WAYBILL.model_copy(update={"fields": [f for f in AIR_WAYBILL.fields if f.id == "gross_weight"], "checks": []})
    _mode(monkeypatch, "on")
    t = _tiers(WRONG_BUT_VALID, {"glm": SECOND}, template=one)
    assert set(t) == {"gross_weight"} and set(recorded[0]) == {"gross_weight"} and t["gross_weight"].value == "250.0"


def test_without_a_layout_or_a_template_box_nothing_is_associated_so_nothing_changes(monkeypatch, recorded):
    _mode(monkeypatch, "on")
    assert _tiers(WRONG_BUT_VALID, {"glm": SECOND}, layout=False)["gross_weight"].value == "260.0"
    assert recorded[0]["gross_weight"].reason == "none_supported"


def _box_scan(**change):
    region = SimpleNamespace(drawn_box=(0, 0, 1, 1), grown_box=None, word_boxes=[], flags=set())
    base = {"layer": SimpleNamespace(source="ocr"), "assignments": {"gross_weight": region}, "anchors_passed": True, "aligned": True,
            "registered": frozenset(), "contested": lambda f: False}
    return SimpleNamespace(**{**base, **change})


# The value is on the page but not under its heading (the heading is missing): only the matched template's own box can associate it.
NO_HEADING = form(headings={"gross": None})


def test_the_matched_template_box_counts_as_association(monkeypatch, recorded):
    _mode(monkeypatch, "shadow")
    _tiers(WRONG_BUT_VALID, {"glm": SECOND}, words=NO_HEADING, scan=_box_scan(), template_read={"gross_weight": "250.0"})
    assert recorded[0]["gross_weight"].reason == "only_supported"


@pytest.mark.parametrize("scan", [_box_scan(aligned=False), _box_scan(anchors_passed=False), _box_scan(contested=lambda f: True), None])
def test_a_template_mismatch_or_contested_box_is_no_evidence(monkeypatch, recorded, scan):
    _mode(monkeypatch, "shadow")
    _tiers(WRONG_BUT_VALID, {"glm": SECOND}, words=NO_HEADING, scan=scan, template_read={"gross_weight": "250.0"})
    assert recorded[0]["gross_weight"].reason == "none_supported"


def test_the_template_box_never_overrules_a_value_under_another_heading(monkeypatch, recorded):
    _mode(monkeypatch, "shadow")  # 300.0 is printed under "Chargeable Weight", whatever a misplaced box read
    _tiers({"gross_weight": "260.0"}, {"glm": {"gross_weight": "300.0"}}, scan=_box_scan(), template_read={"gross_weight": "300.0"})
    assert recorded[0]["gross_weight"].reason == "none_supported"


@pytest.mark.parametrize("registered, box_association", [(frozenset({"gross_weight"}), True), (frozenset(), False)])
def test_a_template_box_the_tiers_would_not_trust_is_no_evidence(monkeypatch, recorded, registered, box_association):
    monkeypatch.setattr(config, "TEMPLATE_BOX_ASSOCIATION", box_association)
    _mode(monkeypatch, "shadow")
    _tiers(WRONG_BUT_VALID, {"glm": SECOND}, words=NO_HEADING, scan=_box_scan(registered=registered), template_read={"gross_weight": "250.0"})
    assert recorded[0]["gross_weight"].reason == "none_supported"


# ------------------------------------------------------------------------------------------------------- the selector alone

def _select(values, engines, supported_values=(), failing=()):
    return candidate_selector.select(
        ["f"], "p", values, engines, rule_fails=lambda vals: {"f"} if vals.get("f") in failing else set(),
        grounded=lambda fid, v: v in supported_values, associated=lambda fid, v: True, equal=lambda fid, a, b: a.lower() == b.lower())["f"]


def test_two_supported_values_are_ambiguous_and_keep_the_primary():
    s = _select({"f": "x"}, {"a": {"f": "y"}, "b": {"f": "z"}}, supported_values={"y", "z"})
    assert (s.value, s.engine, s.reason) == ("x", None, "ambiguous") and len(s.candidates) == 3


def test_engines_giving_the_same_value_are_one_candidate():
    s = _select({"f": "x"}, {"a": {"f": "Y"}, "b": {"f": "y"}}, supported_values={"Y", "y"})
    assert s.reason == "only_supported" and s.engine == "a" and [c.engines for c in s.candidates] == [("p",), ("a", "b")]


def test_a_value_failing_its_rule_is_not_supported():
    assert _select({"f": "x"}, {"a": {"f": "y"}}, supported_values={"y"}, failing={"y"}).reason == "none_supported"


def test_no_reader_read_the_field():
    s = _select({"f": ""}, {"a": {"f": " "}, "b": {}})
    assert (s.value, s.reason, s.candidates) == ("", "no_candidates", ())


# ----------------------------------------------------------------------------------------------------------- the report

def _selector_record(before, after, label_reason="only_supported"):
    stages = {"post_label_rules": {"gross_weight": before}, "post_fallback": {"gross_weight": before}, "post_template": {"gross_weight": before}}
    rec = _record(0, final={"gross_weight": before}, stages=stages)
    rec["stages"]["selector"] = {**rec["stages"]["post_template"], "gross_weight": after}
    rec["selector_reasons"] = {"gross_weight": label_reason}
    return rec


@pytest.mark.parametrize("before, after, label, transition", [
    ("260.0", "250.0", "250.0", "wrong_to_right"),
    ("250.0", "260.0", "250.0", "right_to_wrong"),
    ("260.0", "270.0", "250.0", "wrong_to_other_wrong"),
    ("250.0", "250.0", "250.0", "unchanged"),
])
def test_the_report_counts_each_selector_transition_by_label_kind(before, after, label, transition):
    rep = trace_report.report([_selector_record(before, after)], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], gross_weight=label))
    t = rep["targets"]["digital"]
    assert t["selector:nonblank_label"][transition] == 1
    # Every other field has a blank label and an unchanged blank value.
    assert t["selector:all"][transition] == (len(FIELDS) if transition == "unchanged" else 1)
    assert t["selector_reasons"]["only_supported"] == 1


def test_the_report_counts_false_fills_and_erasures():
    rep = trace_report.report([_selector_record("", "250.0")], _status(n=1), {"doc0": "digital"}, _labels(["doc0"]))
    s = rep["targets"]["digital"]["selector"]
    assert (s["fills"], s["false_fills"], s["erased"]) == (1, 1, 0)
    assert rep["targets"]["digital"]["selector:blank_label"]["wrong_to_right"] == 0


def test_no_selector_section_when_it_did_not_run():
    rep = trace_report.report([_record(0)], _status(n=1), {"doc0": "digital"}, _labels(["doc0"]))
    assert "selector" not in rep["targets"]["digital"]
