"""Synthetic samples only. Full, upper and lower frames have their own normalized boxes."""
import io
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw, ImageFilter

from app import config
from app.modules import pipeline, type_identification as identify
from app.modules.template_store import get_latest_template
from scripts.seed_templates import AIR_WAYBILL
from tests.page_fixtures import _font
from tests.test_template_hint import _meta
from tests.test_page_pipeline import page_mode  # noqa: F401
from tests.test_selective_fields import readers  # noqa: F401


def sample():
    page = Image.new("RGB", (1000, 1600), "white")
    draw = ImageDraw.Draw(page)
    for y, text in [(60, "AIR WAYBILL"), (350, "EUR"), (650, "CARGO DETAILS"),
                    (860, "ROUTING DETAILS"), (1150, "GBP"), (1450, "DELIVERY NOTE")]:
        draw.text((95, y), text, font=_font(40), fill="black")
    return page


def png(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def layout(name, kind):
    height = 1600 if kind == "full" else 800
    first = "ROUTING DETAILS" if kind == "lower" else "AIR WAYBILL"
    last = "CARGO DETAILS" if kind == "upper" else "DELIVERY NOTE"
    return {
        "template_id": name,
        "anchors": [
            {"text": first, "bbox": [.06, 40 / height, .65, 135 / height], "match_threshold": .85},
            {"text": last, "bbox": [.06, 1 - 175 / height, .65, 1 - 75 / height], "match_threshold": .85},
        ],
        "fields": [{"id": "currency", "label": "Currency", "bbox": [.06, 320 / height, .35, 430 / height],
                    "data_type": "string", "confidence_floor": .75}],
        "hints": {"hint_only": True, "sample_layout": kind, "sample_aspect_ratio": 1000 / height},
    }


@pytest.fixture
def layouts(client, unique_doc_type):
    out = {}
    for kind in ("full", "upper", "lower"):
        name = unique_doc_type + "_" + kind
        assert client.post("/templates", json=layout(name, kind)).status_code == 201
        out[kind] = get_latest_template(name)
    return out


def test_actual_crop_anchors_and_coordinates(layouts, monkeypatch):
    # Exercise auto-detection without making other tests scan these fixtures.
    candidates = {t.template_id: t for t in layouts.values()}
    for template in candidates.values():
        template.hints.hint_only = False
    monkeypatch.setattr(identify, "list_known_doc_types", lambda: list(candidates))
    monkeypatch.setattr(identify, "get_latest_template", candidates.get)
    monkeypatch.setattr(config, "READER_MODE", "template")
    page = sample()
    for kind, image, value in [("full", page, "EUR"), ("upper", page.crop((0, 0, 1000, 800)), "EUR"),
                               ("lower", page.crop((0, 800, 1000, 1600)), "GBP")]:
        data = png(image)
        template = layouts[kind]
        assert identify.identify_document_type(data).template_id == template.template_id
        result = pipeline.process_page(data, 0, template.template_id)
        assert result.result.template_matched
        assert list(result.result.fields) == ["currency"]
        assert result.result.fields["currency"].value == value
        assert result.result.fields["currency"].approval_tier != "auto"
        meta = _meta(result.extraction_result_id)
        assert meta["template_hint"]["layout"] == kind
        x0, y0, x1, y1 = meta["field_boxes"]["currency"]
        assert x0 < .13 < x1 and y0 < 375 / image.height < y1


@pytest.mark.parametrize("variant", ["upper", "lower", "rotated", "blurred", "padded"])
def test_full_frame_rejects_partial_or_unreadable_page(layouts, variant):
    page = sample()
    if variant == "upper":
        page = page.crop((0, 0, 1000, 800))
    elif variant == "lower":
        page = page.crop((0, 800, 1000, 1600))
    elif variant == "rotated":
        page = page.rotate(90, expand=True)
    elif variant == "blurred":
        page = page.filter(ImageFilter.GaussianBlur(22))
    else:
        page.paste("white", (0, 800, 1000, 1600))
    outcome = identify.identify_document_type(png(page), layouts["full"].template_id)
    assert not outcome.confirmed and outcome.reason == "no_match" and outcome.alignment is None


def test_slight_clip_and_rescaling_keep_visible_anchors(layouts):
    image = sample().crop((0, 12, 1000, 1590)).resize((800, 1262))
    assert identify.identify_document_type(png(image), layouts["full"].template_id).confirmed


def test_wrong_frame_rejected_before_registration_and_ocr(layouts, monkeypatch):
    monkeypatch.setattr(identify, "read_page_words", Mock(side_effect=AssertionError))
    monkeypatch.setattr(identify, "_score_anchor", Mock(side_effect=AssertionError))
    full = layouts["full"].model_copy(update={"landmarks": AIR_WAYBILL.landmarks})
    result = identify.identify_document_type(png(sample().crop((0, 0, 1000, 800))), full.template_id, requested=full)
    assert not result.confirmed


def test_full_request_on_missing_half_never_reads_neighbour(layouts, monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "template")
    monkeypatch.setattr(pipeline, "extract_page_fields", Mock(side_effect=AssertionError))
    full = layouts["full"]
    result = pipeline.process_page(png(sample().crop((0, 800, 1000, 1600))), 0, full.template_id, template_version=1)
    assert result.reader == "manual" and not result.result.template_matched
    assert list(result.result.fields) == ["currency"] and result.result.fields["currency"].value == ""
    assert len(result.field_review_queue_ids) == 1
    meta = _meta(result.extraction_result_id)
    assert meta["template_hint"]["status"] == "no_match" and "field_boxes" not in meta
    assert meta["template_hint"]["reason"] == "page_shape"


def test_same_shape_requires_anchors_spanning_the_sample(layouts, monkeypatch):
    template = layouts["upper"]
    first, last = template.anchors
    template.anchors = [first, first.model_copy(update={"text": "Other"}), last]
    template.hints.min_anchors_matching = 2
    monkeypatch.setattr(identify, "_score_anchor", Mock(side_effect=[100, 100, 0]))
    assert not identify._check_template(sample(), template)[0]


def test_layout_versions_and_missing_geometry(client, layouts):
    name = layouts["full"].template_id
    assert client.post("/templates", json=layout(name, "upper")).status_code == 422
    body = layout(name, "full")
    del body["hints"]["sample_aspect_ratio"]
    assert client.post("/templates", json=body).status_code == 422
    body = layout(name, "full")
    body["anchors"].pop()
    assert client.post("/templates", json=body).status_code == 422
    body = layout(name, "full")
    body["anchors"][0]["match_threshold"] = 0
    assert client.post("/templates", json=body).status_code == 422
    assert get_latest_template(name).version == 1


def test_legacy_ratio_is_opt_in(layouts, monkeypatch):
    template = layouts["full"]
    template.hints = template.hints.model_copy(update={"sample_layout": None, "sample_aspect_ratio": None, "page_aspect_ratio": .625})
    monkeypatch.setattr(identify, "_score_anchor", lambda *args: 100)
    cropped = png(sample().crop((0, 0, 1000, 800)))
    for enabled in (False, True):
        monkeypatch.setattr(config, "CHECK_PAGE_SHAPE", enabled)
        result = identify.identify_document_type(cropped, template.template_id, requested=template)
        assert result.confirmed is (not enabled)


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_sparse_rotations_use_verified_anchors(layouts, monkeypatch, angle):
    from app.modules import page_prep

    monkeypatch.setattr(config, "READER_MODE", "template")
    monkeypatch.setattr(config, "ORIENTATION_CORRECTION", True)
    original = page_prep.correct_orientation
    def missed_turn(data, threshold, estimate=None):
        return original(data, threshold, estimate or page_prep.OrientationEstimate(0, 0, "osd"))
    monkeypatch.setattr(page_prep, "correct_orientation", missed_turn)
    data = png(sample().crop((0, 800, 1000, 1600)).rotate(angle, expand=True))
    result = pipeline.process_page(data, 0, layouts["lower"].template_id)
    assert result.result.template_matched
    assert result.result.fields["currency"].value == "GBP"
    assert _meta(result.extraction_result_id)["orientation"]["applied_cw"] == angle


def test_full_on_half_ai_fallback_requires_review(layouts, readers):
    data = png(sample().crop((0, 800, 1000, 1600)))
    result = pipeline.process_page(data, 0, layouts["full"].template_id)
    assert readers == [["currency"]]
    assert result.result.fields["currency"].value == "Sample"
    assert not result.result.template_matched
    assert list(result.result.fields) == ["currency"]
    assert result.result.fields["currency"].approval_tier == "review"
    assert len(result.field_review_queue_ids) == 1
    assert "field_boxes" not in _meta(result.extraction_result_id)


def test_readers_cannot_invent_missing_half(layouts, readers, monkeypatch):
    from app.modules import page_pipeline
    from app.modules.grounding import PageText

    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr="different"))
    result = pipeline.process_page(png(sample().crop((0, 800, 1000, 1600))), 0, layouts["full"].template_id)
    field = result.result.fields["currency"]
    assert field.value == "" and not field.source_text and field.approval_tier == "review"
    assert len(result.field_review_queue_ids) == 1


def test_full_schema_does_not_escape_mismatch_guard(client, unique_doc_type, monkeypatch):
    body = layout(unique_doc_type, "full")
    body["fields"] = [f.model_dump(mode="json") for f in AIR_WAYBILL.fields]
    assert client.post("/templates", json=body).status_code == 201
    monkeypatch.setattr(config, "READER_MODE", "template")
    result = pipeline.process_page(png(sample().crop((0, 0, 1000, 800))), 0, unique_doc_type)
    assert not result.result.template_matched
    assert len(result.field_review_queue_ids) == len(result.result.fields) == 33
    assert all(f.value == "" for f in result.result.fields.values())


def test_slight_skew_and_shared_header(layouts):
    page = sample().crop((0, 0, 1000, 800))
    assert identify.identify_document_type(png(page.rotate(1, fillcolor="white")), layouts["upper"].template_id).confirmed
    # An otherwise identical sample has the same header and value but a different footer.
    page.paste(sample().crop((0, 1400, 1000, 1600)), (0, 600))
    assert not identify.identify_document_type(png(page), layouts["upper"].template_id).confirmed


def test_shifted_identical_neighbours_and_digital_overflow(layouts, monkeypatch):
    from tests.test_box_assign import _field, _line
    from app.models.text_layer import TextLayer

    monkeypatch.setattr(config, "TEMPLATE_ASSIGN", "grow_digital")
    template = layouts["full"]
    template.fields = [
        _field("shipper_address", (.09, .19, .25, .215), multiline=True),
        _field("gross_weight", (.15, .46, .205, .485)),
        _field("chargeable_weight", (.225, .46, .28, .485)),
    ]
    words = (_line("99 TEST STREET", .10, .20) + _line("TEST CITY", .10, .214)
             + _line("1835", .23, .47) + _line("1835", .305, .47))
    shifts = {fid: (.075, 0) for fid in ("gross_weight", "chargeable_weight")}
    scan = pipeline._scan(template, None, TextLayer(words=tuple(words)), None, shifts)
    assert scan.assignments["shipper_address"].value.split() == ["99", "TEST", "STREET", "TEST", "CITY"]
    evidence = pipeline._field_boxes(template, None, shifts)
    for fid, x in [("gross_weight", .23), ("chargeable_weight", .305)]:
        assignment = scan.assignments[fid]
        assert assignment.value == "1835"
        assert list(assignment.drawn_box) == evidence[fid]
        assert evidence[fid][0] < x < evidence[fid][2]
    assert pipeline._scan(template, b"", None, None) is None


def test_even_confirmed_two_reader_agreement_on_crop_needs_a_person(page_mode, monkeypatch):
    from app.modules import page_pipeline
    from scripts.seed_templates import seed
    from tests.test_page_pipeline import _read, GOOD_AWB

    seed([AIR_WAYBILL])
    schema = get_latest_template("air_waybill")
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "none")
    monkeypatch.setattr(page_pipeline, "read_pages", lambda *a: [_read(n, {"awb_number": GOOD_AWB}) for n in ("page_a", "page_b")])
    for kind, tier in [("full", "auto"), ("lower", "spot_check")]:
        schema.hints.sample_layout = kind
        schema.hints.sample_aspect_ratio = 1.25 if kind == "lower" else .625
        read = page_pipeline.read_page_first(b"", None, schema, None, b"")
        assert read.tiers["awb_number"].tier == tier


def _version(name, kind):
    body = layout(name, kind or "full")
    if kind is None:  # standard anchor matching: no sample layout hint at all
        body["hints"] = {"hint_only": True}
    return body


@pytest.mark.parametrize("old, new, status", [
    ("full", "full", 201),   # same frame
    (None, None, 201),
    (None, "full", 201),     # opting a full-page template into the shape check keeps its frame
    (None, "upper", 422),    # boxes would be read in another frame
    ("full", "lower", 422),
    ("upper", "lower", 422),
    ("full", None, 422),     # dropping the shape check once it is on
])
def test_a_new_version_keeps_the_sample_frame(client, unique_doc_type, old, new, status):
    assert client.post("/templates", json=_version(unique_doc_type, old)).status_code == 201
    response = client.post("/templates", json=_version(unique_doc_type, new))
    assert response.status_code == status
    if status == 422:
        detail = response.json()["detail"]
        assert ("standard anchor matching" in detail) == (new is None)


def test_a_refused_layout_change_saves_nothing(client, unique_doc_type):
    assert client.post("/templates", json=_version(unique_doc_type, "upper")).status_code == 201
    assert client.post("/templates", json=_version(unique_doc_type, "lower")).status_code == 422
    latest = get_latest_template(unique_doc_type)
    assert latest.version == 1 and latest.hints.sample_layout == "upper"

