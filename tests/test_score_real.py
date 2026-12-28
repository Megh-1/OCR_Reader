"""Exercise the real-document scorer with invented labels and page text only."""

import pytest

from app.modules.grounding import PageText
from scripts import score_real, seed_templates, waybill_forms


@pytest.fixture
def labels(monkeypatch):
    fields = {f.id: "sample" for f in seed_templates.AIR_WAYBILL.fields}
    manifest = [{"doc_id": "example", "kind": "digital"}]
    monkeypatch.setattr(score_real, "load_split", lambda split: (manifest, {"example": fields}, True))
    monkeypatch.setattr(score_real, "_page_text", lambda split, entry: PageText(layer="sample", ocr=""))
    return fields


# Include optional forms even when they aren't seeded by default. A page-only read has no template ID.
@pytest.mark.parametrize("template_id", [
    None,
    seed_templates.AIR_WAYBILL.template_id,
    seed_templates.AIR_WAYBILL_ROUTING.template_id,
    *(form.template_id for form in [*waybill_forms.ALL, *waybill_forms.OPTIONAL]),
])
def test_every_waybill_form_counts_a_wrong_auto_approval(labels, template_id):
    fields = {fid: {"value": value, "tier": "auto"} for fid, value in labels.items()}
    fields["currency"]["value"] = "xyz"
    doc = {"status": "ok", "template_id": template_id, "fields": fields}

    result = score_real.score({"docs": {"example": doc}}, "dev")

    assert result["by_kind"]["digital"] == {
        "documents": 1, "fields": 33, "right": 32, "auto": 33, "wrong_auto": 1, "hallucinations": 1,
    }


def test_acn_missing_and_held_fields_stay_in_denominator(labels):
    doc = {
        "status": "ok",
        "template_id": "air_waybill_acn",
        "fields": {
            "currency": {"value": labels["currency"], "tier": "review"},
            "carrier": {"value": labels["carrier"], "tier": "spot_check"},
        },
    }
    counts = score_real.score({"docs": {"example": doc}}, "dev")["by_kind"]["digital"]
    assert counts == {"documents": 1, "fields": 33, "right": 2, "right_flagged": 2}


@pytest.mark.parametrize("status, template_id", [
    ("ok", seed_templates.BITS_GOA_ID_CARD.template_id),
    ("ok", "air_waybill_unknown"),
    ("failed", "air_waybill_acn"),
    ("refused", "air_waybill_acn"),
])
def test_wrong_type_and_unsuccessful_reads_still_count_as_wrong(labels, status, template_id):
    fields = {"currency": {"value": labels["currency"], "tier": "auto"}}
    doc = {"status": status, "template_id": template_id, "fields": fields}
    counts = score_real.score({"docs": {"example": doc}}, "dev")["by_kind"]["digital"]
    assert counts == {"documents": 1, "fields": 33}


# Day 1 hand-checks of the ACN correction (PR #17): one valid, one invalid and one blank case on the ACN form,
# scored by the corrected scorer and by the scorer as it was before (without "air_waybill_acn" in AWB_TEMPLATES).
PRE_ACN_TEMPLATES = score_real.AWB_TEMPLATES - {"air_waybill_acn"}


def _acn_doc(labels, overrides):
    fields = {fid: {"value": value, "tier": "auto"} for fid, value in labels.items()}
    fields.update(overrides)
    return {"docs": {"example": {"status": "ok", "template_id": "air_waybill_acn", "fields": fields}}}


@pytest.mark.parametrize("case, overrides, label_override, expected", [
    # Every value right and at auto.
    ("valid", {}, {}, {"right": 33, "auto": 33, "wrong_auto": 0}),
    # One value wrong at auto: counted wrong, wrong at auto, and a hallucination (it is not on the page).
    ("invalid", {"currency": {"value": "xyz", "tier": "auto"}}, {},
     {"right": 32, "auto": 33, "wrong_auto": 1, "hallucinations": 1}),
    # A field printed empty, read as empty and sent to review: right but flagged, never auto.
    ("blank", {"accounting_information": {"value": "", "tier": "review"}}, {"accounting_information": ""},
     {"right": 33, "auto": 32, "wrong_auto": 0, "right_flagged": 1}),
])
def test_acn_hand_checks_corrected_scorer(labels, case, overrides, label_override, expected):
    labels.update(label_override)
    counts = score_real.score(_acn_doc(labels, overrides), "dev")["by_kind"]["digital"]
    assert counts == {"documents": 1, "fields": 33, **expected}, case


@pytest.mark.parametrize("overrides", [{}, {"currency": {"value": "xyz", "tier": "auto"}}])
def test_pre_acn_scorer_counted_every_acn_field_wrong(labels, monkeypatch, overrides):
    # The old scorer dropped the whole ACN read: 0 right and 0 auto, so a wrong auto-approval was invisible.
    monkeypatch.setattr(score_real, "AWB_TEMPLATES", PRE_ACN_TEMPLATES)
    counts = score_real.score(_acn_doc(labels, overrides), "dev")["by_kind"]["digital"]
    assert counts == {"documents": 1, "fields": 33}


def test_correction_changes_nothing_for_reads_without_the_acn_template(labels, monkeypatch):
    # Predictions made before the ACN template existed (baseline B, commit 4da1f2f) score the same under both scorers.
    fields = {fid: {"value": value, "tier": "auto"} for fid, value in labels.items()}
    fields["currency"] = {"value": "xyz", "tier": "spot_check"}
    results = {"docs": {"example": {"status": "ok", "template_id": "air_waybill", "fields": fields}}}
    new = score_real.score(results, "dev")
    monkeypatch.setattr(score_real, "AWB_TEMPLATES", PRE_ACN_TEMPLATES)
    assert score_real.score(results, "dev") == new


def test_a_right_value_the_page_check_missed_is_split_out_of_hallucinations(labels, monkeypatch):
    # A scan where Tesseract read nothing useful: every value is right, every value "matches nothing on the page".
    monkeypatch.setattr(score_real, "_page_text", lambda split, entry: PageText(layer="", ocr="unreadable noise"))
    fields = {fid: {"value": value, "tier": "review"} for fid, value in labels.items()}
    fields["currency"] = {"value": "xyz", "tier": "review"}
    results = {"docs": {"example": {"status": "ok", "template_id": "air_waybill", "fields": fields}}}

    counts = score_real.score(results, "dev")["by_kind"]["digital"]

    # The existing counts are unchanged; the diagnostic says 32 of the 33 "hallucinations" are right values.
    assert counts == {"documents": 1, "fields": 33, "right": 32, "right_flagged": 32, "hallucinations": 33, "unsupported_right": 32}
    assert "| 33 (32) |" in score_real.table("x", score_real.score(results, "dev"))
