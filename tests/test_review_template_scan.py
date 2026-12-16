"""The review evidence with the template scan (Stage 8): the highlight is the region a box grew to, with the drawn box, box_assign's flags
and how the value was tied to its field. Synthetic values only."""

from types import SimpleNamespace

from app.modules import evidence, pipeline

REGION = {"drawn_box": [0.10, 0.20, 0.20, 0.22], "grown_box": [0.10, 0.20, 0.31, 0.22], "flags": ["overflow_right"]}


def test_a_template_read_is_highlighted_on_its_grown_region():
    field = {"value": "ACME TEST EXPORTS", "field_associated": True, "association": {"source": "template_box"}}
    out = evidence.with_region(evidence._outcome("template", "ACME TEST EXPORTS", [REGION["drawn_box"]]), REGION, field)
    assert out["boxes"] == [REGION["grown_box"]] and out["drawn_box"] == REGION["drawn_box"] and out["flags"] == ["overflow_right"]
    assert out["association_source"] == "template_box" and out["reliable"]


def test_a_value_found_elsewhere_keeps_its_candidates_and_only_gains_the_flags():
    field = {"value": "X", "field_associated": False}
    base = evidence._outcome("elsewhere", "X", candidates=[[[0.5, 0.5, 0.6, 0.52]]])
    out = evidence.with_region(base, dict(REGION, flags=["contested"]), field)
    assert out["candidates"] == base["candidates"] and out["flags"] == ["contested"] and "drawn_box" not in out
    assert out["association_source"] is None


def test_without_a_template_scan_the_evidence_is_as_before():
    base = evidence._outcome("template", "X", [REGION["drawn_box"]])
    out = evidence.with_region(base, None, {"value": "X", "field_associated": True, "association": {"source": "label"}})
    assert out["boxes"] == base["boxes"] and out["association_source"] == "label"


def test_the_regions_stored_come_from_the_page_first_tiers_or_the_template_reader():
    tiers = {"a": SimpleNamespace(template_box={"drawn_box": [0, 0, 0.1, 0.1], "grown_box": [0, 0, 0.2, 0.1], "flags": [], "word_boxes": []}),
             "b": SimpleNamespace(template_box=None)}
    assert set(pipeline._scan_regions(SimpleNamespace(fields={}), SimpleNamespace(tiers=tiers))) == {"a"}
    fields = {"a": SimpleNamespace(assignment={"source": "page_words", "drawn_box": [0, 0, 0.1, 0.1], "grown_box": [0, 0, 0.2, 0.1], "flags": []}),
              "b": SimpleNamespace(assignment={"source": "crop", "drawn_box": [0, 0, 0.1, 0.1], "grown_box": None, "flags": []}),
              "c": SimpleNamespace(assignment=None)}
    assert set(pipeline._scan_regions(SimpleNamespace(fields=fields), None)) == {"a"}
