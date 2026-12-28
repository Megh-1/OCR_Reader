import json

import pytest

from scripts import dev_diagnostics as diag


@pytest.mark.parametrize("got,want,category", [
    ("filled", "", "filled_blank"),
    ("", "missing", "omitted"),
    ("other text", "expected", "matches_other_field"),
    ("A-BC", "ABC", "punctuation_or_spacing"),
    ("ABC", "ABC DE", "partial"),
    ("ABC DE", "ABC", "extra_text"),
    ("ABC", "ADC", "one_substitution"),
    ("AB", "CD", "other_difference"),
])
def test_observable_differences(got, want, category):
    assert diag.mismatch("rate_class", got, want, {"other": "other text"}) == category


def inputs():
    docs, rows, manifest = {}, [], []
    for kind in ("digital", "scan"):
        d = "secret_" + kind
        manifest.append({"doc_id": d, "kind": kind})
        fields = {}
        for fid in sorted(diag.FIELDS):
            rows.append(dict(doc_id=d, field_id=fid, value="private_" + fid, verified_by="secret_reviewer"))
            fields[fid] = {"value": "private_" + fid, "tier": "auto"}
        docs[d] = {"fields": fields, "status": "ok"}
    return manifest, rows, docs


def test_no_private_data_or_double_count():
    manifest, rows, docs = inputs()
    docs["secret_scan"]["fields"]["agent_iata_code"]["value"] = "confidential"
    docs["secret_digital"]["fields"]["hs_code"] = {"value": "", "tier": "review"}
    data = diag.analyse(manifest, rows, docs, lambda *args: 2)
    assert data["counts"] == {
        "digital": dict(fields=33, right=32, auto=32, wrong_auto=0),
        "scan": dict(fields=33, right=32, auto=33, wrong_auto=1),
    }
    assert sum(e["count"] for e in data["errors"]) == 2
    assert {e["reader_mask"] for e in data["errors"]} == {2}
    assert not any(s in json.dumps(data) for s in ("secret", "private_", "confidential"))


@pytest.mark.parametrize("bad", ["missing", "duplicate", "doc", "unexpected", "failed", "kind", "verified", "mask"])
def test_refuses_partial_or_untrusted_inputs(bad):
    manifest, rows, docs = inputs()
    if bad == "missing":
        rows.pop()
    if bad == "duplicate":
        rows.append(rows[0])
    if bad == "doc":
        docs.pop("secret_scan")
    if bad == "unexpected":
        rows[0]["field_id"] = "private"
    if bad == "failed":
        docs["secret_scan"]["status"] = "failed"
    if bad == "kind":
        manifest[0]["kind"] = "private"
    if bad == "verified":
        rows[1]["verified_by"] = " "
    if bad == "mask":
        rows[1]["value"] = ""
    with pytest.raises(ValueError) as err:
        diag.analyse(manifest, rows, docs, lambda *args: "private")
    assert "private" not in str(err.value)


def test_uses_production_comparison_and_no_observation():
    manifest, rows, docs = inputs()
    for item in rows:
        if item["field_id"] == "total_charge":
            item["value"] = "1,234.00"
            docs[item["doc_id"]]["fields"]["total_charge"]["value"] = "1234"
    assert not diag.analyse(manifest, rows, docs)["errors"]
    rows[0]["value"] = ""
    assert diag.analyse(manifest, rows, docs)["errors"][0]["reader_mask"] is None
