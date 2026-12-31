"""CROP_REREAD (V14 Day 3): app/modules/crop_reread.py and its use in page_tiers.tier_fields. Synthetic values and images only."""

import importlib
import io
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app import config
from app.modules import crop_reread, read_trace
from app.modules.crop_reread import Reread
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_reader import AWB_READER, build_prompt, build_skeleton_prompt
from app.modules.page_tiers import tier_fields
from app.modules.vlm_reader.engines import EngineSpec
from scripts import trace_report
from scripts.dev_diagnostics import FIELDS
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import form, page_string
from tests.test_read_trace import _labels, _record, _status

GROSS_BOX = (0.21, 0.465, 0.33, 0.48)  # where tests/layout_fixtures.form prints the gross weight, under its heading at y 0.45


def _scan(**change):
    region = SimpleNamespace(drawn_box=GROSS_BOX, grown_box=None, word_boxes=[], flags=set())
    base = {"layer": SimpleNamespace(source="ocr"), "assignments": {"gross_weight": region}, "anchors_passed": True, "aligned": True,
            "registered": frozenset(), "contested": lambda f: False}
    return SimpleNamespace(**{**base, **change})


class FakeReread:
    """A reread that answers `value` (None: the call failed) and records every call."""

    def __init__(self, value):
        self.value, self.calls = value, []

    def __call__(self, fid, trigger, box, headings):
        self.calls.append((fid, trigger, box, tuple(headings)))
        value = self.value(fid) if callable(self.value) else self.value
        return Reread(fid, trigger, value, ("ok",) if value is not None else ("timeout",), 1.5, (900, 300))


def _tiers(primary, others=None, *, reread=None, scan="default", template=AIR_WAYBILL, words=None):
    others = {name: dict(v) for name, v in (others or {}).items()}
    words = form() if words is None else words
    return tier_fields(template, {k: (v, v) for k, v in primary.items()}, "qwen", others, PageText(layer=page_string(words), ocr=""),
                       PageLayout(words, template.fields), scan=_scan() if scan == "default" else scan, page_engines=list(others),
                       reread=reread)


@pytest.fixture()
def recorded(monkeypatch):
    seen = []
    monkeypatch.setattr(read_trace, "rereads", lambda reads, keep, values: seen.append((reads, keep, values)))
    return seen


def _mode(monkeypatch, mode):
    monkeypatch.setattr(config, "CROP_REREAD", mode)


WRONG = {"gross_weight": "260.0"}  # passes the weight rule, not on the page: the form prints 250.0 under "Gross Weight"
RIGHT = {"gross_weight": "250.0"}


def _as_dicts(tiers):
    return {fid: vars(t) for fid, t in tiers.items()}


# ----------------------------------------------------------------------------------------------------------- switch and shadow

def test_off_by_default_makes_no_call(recorded):
    assert config.CROP_REREAD == "off"
    fake = FakeReread("250.0")
    assert _tiers(WRONG, reread=fake)["gross_weight"].value == "260.0"
    assert fake.calls == [] and recorded == []


def test_an_unknown_mode_is_refused(monkeypatch):
    monkeypatch.setenv("CROP_REREAD", "twice")
    with pytest.raises(ValueError, match="CROP_REREAD"):
        importlib.reload(config)
    monkeypatch.setenv("CROP_REREAD", "off")
    importlib.reload(config)


@pytest.mark.parametrize("primary, others, answer", [
    (WRONG, {}, "250.0"),  # it would be kept
    (WRONG, {"glm": RIGHT}, "250.0"),
    (RIGHT, {"glm": WRONG}, "260.0"),  # a supported primary is never replaced
    (WRONG, {}, ""),
    (WRONG, {}, None),
])
def test_shadow_gives_exactly_the_tiers_and_values_of_off(monkeypatch, recorded, primary, others, answer):
    off = _as_dicts(_tiers(primary, others, reread=FakeReread(answer)))
    _mode(monkeypatch, "shadow")
    fake = FakeReread(answer)
    assert _as_dicts(_tiers(primary, others, reread=fake)) == off
    assert len(fake.calls) == 1 and len(recorded) == 1  # the extra read is made and recorded


# --------------------------------------------------------------------------------------------------------------- the trigger

def test_an_ungrounded_primary_triggers_and_a_supported_reread_is_kept_for_review(monkeypatch, recorded):
    _mode(monkeypatch, "on")
    fake = FakeReread("250.0")
    g = _tiers(WRONG, reread=fake)["gross_weight"]
    assert [c[:2] for c in fake.calls] == [("gross_weight", "ungrounded")]
    assert g.value == "250.0" and g.tier == "review" and "crop_reread" in g.reasons and g.agreed is False
    assert g.engines[0] == "qwen_reread"
    _reads, keep, values = recorded[0]
    assert keep == {"gross_weight": "250.0"} and values["gross_weight"] == "260.0"


def test_disagreement_triggers_even_when_the_primary_is_on_the_page(monkeypatch):
    _mode(monkeypatch, "on")
    fake = FakeReread("250.0")
    g = _tiers(RIGHT, {"glm": WRONG}, reread=fake)["gross_weight"]
    assert [c[:2] for c in fake.calls] == [("gross_weight", "disagreement")]
    assert g.value == "250.0" and "crop_reread" not in g.reasons  # equal to the primary: a correlated read confirms nothing and changes nothing


def test_agreement_on_a_grounded_value_makes_no_call(monkeypatch):
    _mode(monkeypatch, "on")
    fake = FakeReread("999.0")
    _tiers(RIGHT, {"glm": RIGHT}, reread=fake)
    _tiers({"gross_weight": ""}, {"glm": {"gross_weight": ""}}, reread=fake)  # a blank target that every reader left blank
    assert fake.calls == []


def test_a_blank_other_vote_is_no_disagreement(monkeypatch):
    _mode(monkeypatch, "on")
    fake = FakeReread("999.0")
    _tiers(RIGHT, {"glm": {"gross_weight": ""}}, reread=fake)
    assert fake.calls == []


@pytest.mark.parametrize("scan", [None, _scan(aligned=False), _scan(anchors_passed=False), _scan(contested=lambda f: True),
                                  _scan(assignments={})])
def test_without_reliable_alignment_the_field_takes_its_normal_review(monkeypatch, recorded, scan):
    _mode(monkeypatch, "on")
    fake = FakeReread("250.0")
    assert _tiers(WRONG, reread=fake, scan=scan)["gross_weight"].value == "260.0"
    assert fake.calls == []


def test_at_most_one_reread_per_field_and_only_fields_with_a_box(monkeypatch):
    _mode(monkeypatch, "on")
    fake = FakeReread(lambda fid: "250.0")
    _tiers({**WRONG, "chargeable_weight": "999.0"}, {"glm": {"gross_weight": "270.0", "chargeable_weight": "300.0"}}, reread=fake)
    assert [c[0] for c in fake.calls] == ["gross_weight"]  # chargeable_weight is uncertain too, but the template places only gross_weight


def test_the_heading_boxes_of_the_field_are_passed_with_its_box(monkeypatch):
    _mode(monkeypatch, "on")
    fake = FakeReread("250.0")
    _tiers(WRONG, reread=fake)
    [(_, _, box, headings)] = fake.calls
    assert box == GROSS_BOX and headings and all(h[3] <= box[1] for h in headings)  # "Gross Weight" is printed above its value


def test_a_field_the_selector_already_replaced_is_not_reread(monkeypatch):
    _mode(monkeypatch, "on")
    monkeypatch.setattr(config, "CANDIDATE_SELECTOR", "on")
    fake = FakeReread("250.0")
    g = _tiers(WRONG, {"glm": RIGHT}, reread=fake)["gross_weight"]
    assert g.value == "250.0" and "candidate_selected" in g.reasons and fake.calls == []


# ---------------------------------------------------------------------------------------------------- what is kept, and what not

@pytest.mark.parametrize("answer", [
    None,  # the call failed or timed out
    "",  # a blank reread never erases
    "260.0",  # the same value
    "250.0 300.0",  # spillover into the next cell: fails the field's rule
    "300.0",  # the adjacent cell's value: on the page, passes the rule, but under "Chargeable Weight"
    "270.0",  # another value that is not on the page
])
def test_only_a_supported_reread_replaces_an_unsupported_value(monkeypatch, answer):
    _mode(monkeypatch, "on")
    g = _tiers(WRONG, reread=FakeReread(answer))["gross_weight"]
    assert g.value == "260.0" and "crop_reread" not in g.reasons


def test_a_supported_primary_is_never_replaced(monkeypatch):
    _mode(monkeypatch, "on")
    assert _tiers(RIGHT, {"glm": WRONG}, reread=FakeReread("300.0"))["gross_weight"].value == "250.0"


def test_on_never_makes_anything_auto(monkeypatch):
    cases = [(WRONG, {}), (WRONG, {"glm": RIGHT}), (RIGHT, {"glm": WRONG}), ({"gross_weight": ""}, {"glm": RIGHT})]
    autos_off = [{f for f, t in _tiers(p, o, reread=FakeReread("250.0")).items() if t.tier == "auto"} for p, o in cases]
    _mode(monkeypatch, "on")
    autos_on = [{f for f, t in _tiers(p, o, reread=FakeReread("250.0")).items() if t.tier == "auto"} for p, o in cases]
    assert all(on <= off for on, off in zip(autos_on, autos_off))


def test_a_blank_primary_with_a_disagreeing_reader_can_be_filled_only_for_review(monkeypatch):
    _mode(monkeypatch, "on")
    g = _tiers({"gross_weight": ""}, {"glm": {"gross_weight": "270.0"}}, reread=FakeReread("250.0"))["gross_weight"]
    assert g.value == "250.0" and g.tier == "review"


# ------------------------------------------------------------------------------------------------------------- crop and image

def test_the_crop_takes_a_heading_close_above_and_pads_for_the_ruling():
    heading = (0.21, 0.44, 0.31, 0.455)
    x0, y0, x1, y1 = crop_reread.crop_box(GROSS_BOX, [heading])
    assert y0 == pytest.approx(0.44 - crop_reread.CELL_MARGIN) and x0 == pytest.approx(0.21 - crop_reread.CELL_MARGIN)
    assert x1 == pytest.approx(0.33 + crop_reread.CELL_MARGIN) and y1 == pytest.approx(0.48 + crop_reread.CELL_MARGIN)


def test_a_heading_far_away_or_beside_another_column_is_not_taken():
    far = (0.21, 0.20, 0.31, 0.215)
    other_column = (0.60, 0.44, 0.70, 0.455)
    assert crop_reread.crop_box(GROSS_BOX, [far, other_column]) == crop_reread.crop_box(GROSS_BOX)


def test_a_box_at_the_edge_of_a_cropped_page_is_clipped_and_one_off_the_page_is_not_read():
    assert crop_reread.crop_box((0.95, 0.97, 1.2, 1.1)) == pytest.approx((0.95 - crop_reread.CELL_MARGIN, 0.97 - crop_reread.CELL_MARGIN, 1.0, 1.0))
    assert crop_reread.crop_box((1.1, 0.5, 1.3, 0.6)) is None
    fake_spec = EngineSpec(name="qwen", kind="openai_compatible", role="page", url="http://x.invalid/v1", model="m")
    r = crop_reread.reader(_png(), fake_spec, AWB_READER)("gross_weight", "ungrounded", (1.1, 0.5, 1.3, 0.6), [])
    assert r.value is None and r.attempts == () and not r.ok


def _png(size=(1600, 2200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


def test_a_small_crop_is_enlarged_at_most_three_times_and_a_large_one_is_kept_as_is():
    small = Image.open(io.BytesIO(crop_reread.cut(_png(), (0.1, 0.1, 0.2, 0.12))))  # 160 x 44 px
    assert small.size == (480, 132)
    mid = Image.open(io.BytesIO(crop_reread.cut(_png(), (0.0, 0.0, 0.5, 0.1))))  # 800 x 220 px
    assert max(mid.size) == crop_reread.MIN_LONG_EDGE_PX
    big = Image.open(io.BytesIO(crop_reread.cut(_png(), (0.0, 0.0, 1.0, 0.5))))
    assert big.size == (1600, 1100)


SPEC = EngineSpec(name="qwen", kind="openai_compatible", role="page", url="http://engine.invalid/v1", model="m", timeout_s=5)


def test_the_reread_asks_for_the_field_alone_once_and_keeps_the_value_as_read():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"gross_weight": "0250.50"})}}]})

    r = crop_reread.reader(_png(), SPEC, AWB_READER, transport=httpx.MockTransport(handler))("gross_weight", "ungrounded", GROSS_BOX, [])
    assert r.value == "0250.50" and r.attempts == ("ok",) and len(sent) == 1  # leading zero and decimals kept: no normalising
    assert r.crop_px == (690, 255)  # the 230 x 85 px cell with its margin, enlarged by the 3x cap


def test_a_timeout_is_one_failed_attempt_and_never_raises():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    r = crop_reread.reader(_png(), SPEC, AWB_READER, transport=httpx.MockTransport(handler))("gross_weight", "disagreement", GROSS_BOX, [])
    assert r.value is None and len(calls) == 1 and len(r.attempts) == 1


def test_an_image_that_cannot_be_cut_is_a_failed_reread():
    r = crop_reread.reader(b"not an image", SPEC, AWB_READER)("gross_weight", "ungrounded", GROSS_BOX, [])
    assert r.value is None and r.attempts == ("decode_failure",)


# ------------------------------------------------------------------------------------------------------------------- the report

def _reread_record(before, after, *, read=None, kept=None, trigger="ungrounded", seconds=1.25):
    rec = _record(0, final={"gross_weight": after})
    rec["stages"]["pre_reread"] = {f: "" for f in FIELDS} | {"gross_weight": before}
    rec["stages"]["reread"] = {**rec["stages"]["pre_reread"], "gross_weight": after}
    rec["rereads"] = {"gross_weight": {"trigger": trigger, "value": after if read is None else read, "attempts": ["ok"], "seconds": seconds,
                                       "crop_px": [1000, 300], "kept": before != after if kept is None else kept}}
    return rec


def _report(rec, label="250.0"):
    return trace_report.report([rec], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], gross_weight=label))["targets"]["digital"]


def test_the_report_counts_a_fix_with_its_trigger_and_seconds():
    t = _report(_reread_record("260.0", "250.0"))
    assert t["reread"]["fixes"] == 1 and t["reread"]["kept_right"] == 1 and t["reread"]["regressions"] == 0
    assert t["reread:nonblank_label"]["wrong_to_right"] == 1 and t["reread_triggers"] == {"ungrounded": 1}
    assert t["reread_seconds"]["added"] == 1.25 and t["reread"]["reread"] == 1 and t["reread"]["calls"] == 1


def test_the_report_counts_a_regression_and_a_wrong_kept_value():
    t = _report(_reread_record("250.0", "260.0", trigger="disagreement"))
    assert (t["reread"]["regressions"], t["reread"]["kept_wrong"], t["reread"]["fixes"]) == (1, 1, 0)


def test_a_shadow_read_that_was_right_but_not_kept_is_counted_as_read_right():
    t = _report(_reread_record("260.0", "260.0", read="250.0", kept=False))
    assert t["reread"]["read_right"] == 1 and t["reread"]["kept"] == 0 and t["reread"]["fixes"] == 0


def test_failed_and_blank_rereads_are_counted_apart():
    failed = _reread_record("260.0", "260.0", kept=False)
    failed["rereads"]["gross_weight"]["value"] = None
    assert _report(failed)["reread"]["failed"] == 1
    blank = _reread_record("260.0", "260.0", read="", kept=False)
    t = _report(blank)
    assert t["reread"]["blank"] == 1 and t["reread"]["failed"] == 0


def test_no_reread_section_when_it_did_not_run_and_no_value_in_the_report():
    assert "reread" not in _report(_record(0))
    rec = _reread_record("260.0", "250.0")
    assert "250.0" not in json.dumps(trace_report.report([rec], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], gross_weight="250.0")))


def test_a_kept_reread_never_releases_a_field_another_check_held(monkeypatch):
    # The fallback takes the weight, so the total check fails on the primary's rate and holds the total back. A reread that
    # replaces the rate makes the check pass, but that must not release the total.
    from app.modules import page_tiers

    monkeypatch.setattr(config, "SECOND_READER_FALLBACK", True)
    primary = {"chargeable_weight": "30O.0", "rate_charge": "2.60", "total_charge": "750.00", "rate_class": "Q"}
    glm = {"chargeable_weight": "300.0", "rate_charge": "2.60", "total_charge": "750.00", "rate_class": "Q"}
    off = _tiers(primary, {"glm": glm}, reread=FakeReread(None))["total_charge"]
    _mode(monkeypatch, "on")
    monkeypatch.setattr(page_tiers, "_reread", lambda *a: ({}, {"rate_charge": "2.50"}))
    monkeypatch.setattr(read_trace, "rereads", lambda *a: None)
    on = _tiers(primary, {"glm": glm}, reread=FakeReread(None))
    assert on["rate_charge"].value == "2.50" and "crop_reread" in on["rate_charge"].reasons and off.tier == "review"
    assert on["total_charge"].tier == "review" and set(off.reasons) <= set(on["total_charge"].reasons)


# ------------------------------------------------------------------------------------------------------- failures and side effects

def _engine(handler, spec=SPEC):
    return crop_reread.reader(_png(), spec, AWB_READER, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
def test_an_engine_that_stops_answering_is_not_called_again_for_the_page(error):
    # One call per field, each up to the engine's timeout, would outlast the batch job's own timeout and lose the whole document.
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise error("down", request=request)

    read = _engine(handler)
    first = read("gross_weight", "disagreement", GROSS_BOX, [])
    second = read("chargeable_weight", "disagreement", GROSS_BOX, [])
    assert len(calls) == 1 and first.value is None and second.value is None and second.attempts == () and second.seconds == 0.0


def test_a_bad_reply_for_one_field_does_not_stop_the_next_reread():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    read = _engine(handler)
    read("gross_weight", "disagreement", GROSS_BOX, [])
    read("chargeable_weight", "disagreement", GROSS_BOX, [])
    assert len(calls) == 2


def test_an_unexpected_error_is_a_failed_reread_and_never_fails_the_page(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(crop_reread.page_reader, "read_page", boom)
    r = crop_reread.reader(_png(), SPEC, AWB_READER)("gross_weight", "ungrounded", GROSS_BOX, [])
    assert r.value is None and r.attempts == ("other_error",)


@pytest.mark.parametrize("style, sharper", [(None, True), (None, False), ("skeleton", True)])
def test_the_reread_asks_in_the_wording_of_the_engines_page_read(monkeypatch, style, sharper):
    monkeypatch.setattr(config, "READER_PAGE_SHARPER", sharper)
    fid = next(iter(AWB_READER.sharper))
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({fid: "x"})}}]})

    spec = SPEC.model_copy(update={"prompt_style": style}) if style else SPEC
    _engine(handler, spec)(fid, "disagreement", GROSS_BOX, [])
    prompt = sent[0]["messages"][0]["content"][1]["text"]
    want = build_skeleton_prompt([fid], AWB_READER) if style else build_prompt(None, [fid], sharper=sharper, reader=AWB_READER)
    assert prompt == want


def test_a_kept_reread_the_text_layer_overrules_still_says_it_was_reread(monkeypatch):
    _mode(monkeypatch, "on")
    monkeypatch.setattr(config, "TEMPLATE_COMBINE", True)
    words = form()
    g = tier_fields(AIR_WAYBILL, {"gross_weight": ("260.0", "260.0")}, "qwen", {"template_x": {"gross_weight": "300.0"}},
                    PageText(layer=page_string(words), ocr=""), PageLayout(words, AIR_WAYBILL.fields),
                    scan=_scan(layer=SimpleNamespace(source="text_layer")), template_reader="template_x", reread=FakeReread("250.0"))["gross_weight"]
    assert g.value == "300.0" and g.tier == "review" and "template_text_disagrees" in g.reasons and "crop_reread" in g.reasons


def test_the_recorded_reread_is_the_value_after_the_label_rules(monkeypatch, recorded):
    # The report scores this value against the labels: unruled, a reread that is right once the rules apply would count as wrong.
    _mode(monkeypatch, "shadow")
    monkeypatch.setattr(config, "LABEL_RULES", True)
    _tiers(WRONG, reread=FakeReread("\u201c250.0\u201d"))
    assert recorded[0][0]["gross_weight"].value == '"250.0"'
