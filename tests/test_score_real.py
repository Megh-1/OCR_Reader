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
