"""Synthetic uploads through the worker, review queue and strict export."""

from unittest.mock import Mock

import pytest

from app import config
from app.modules import page_pipeline, page_reader, pipeline, type_identification
from app.modules.grounding import PageText
from app.modules.template_store import get_latest_template
from tests.test_batch import image, name_template, redis_conn, run_worker, status, submit  # noqa: F401
from tests.test_template_hint import SPECS, _meta
from tests.test_pipeline import save_template


@pytest.fixture
def readers(monkeypatch):
    monkeypatch.setattr(config, "SELECTIVE_PAGE_READER", True)
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "none")
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(page_pipeline, "engines_reachable", lambda specs: True)
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **kw: PageText(layer="sample", ocr=""))
    monkeypatch.setattr(page_pipeline, "page_words", lambda *a: [])
    seen = []

    def read(specs, image, layer, reader):
        seen.append(reader.ids)
        assert list(page_reader.build_schema(reader=reader)["properties"]) == reader.ids
        assert "carrier" not in page_reader.build_skeleton_prompt(reader=reader)
        fields = {fid: page_reader.ReadField(value="Sample", source_text="") for fid in [*reader.ids, "carrier"]}
        return [page_reader.PageRead(fields=fields, ok=True, reason=None, engine=s.name) for s in specs]

    monkeypatch.setattr(page_pipeline, "read_pages", read)
    return seen


def test_mixed_batch_keeps_one_field_through_review_and_export(client, redis_conn, name_template, readers, monkeypatch):
    monkeypatch.setattr(type_identification, "_score_anchor", Mock(side_effect=[100, 0]))
    batch = submit(client, image("one.jpg"), image("two.jpg"), type_hint=name_template).json()["batch_id"]
    # An edit after submission must not expand either the matching or the missed page.
    field = get_latest_template(name_template).fields[0].model_dump(mode="json")
    save_template(client, name_template, [field, {**field, "id": "added_later", "label": "Extra"}])
    assert get_latest_template(name_template).version == 2
    run_worker(redis_conn)
    docs = status(client, batch)["documents"]
    assert readers == [["name"], ["name"]]
    for doc, matched in zip(docs, [True, False], strict=True):
        page = doc["result"]["pages"][0]
        assert page["result"]["template_matched"] is matched
        assert list(page["result"]["fields"]) == ["name"]
        meta = _meta(page["extraction_result_id"])
        assert meta["template_hint"]["status"] == ("matched" if matched else "no_match")
        if not matched:
            assert "field_boxes" not in meta

    def exported():
        body = client.get(f"/documents/batch/{batch}/export").json()
        return [doc["pages"][0]["fields"] for doc in body["documents"]]

    assert all(list(fs) == ["name"] and fs["name"]["value"] is None for fs in exported())
    entries = client.get("/review", params={"batch_id": batch}).json()
    assert len(entries) == 2
    for item in entries:
        assert item["payload"]["field_id"] == "name"
        assert client.patch(f"/review/{item['id']}", json={"confirmed_value": "Checked"}).is_success
    assert client.get("/review", params={"batch_id": batch}).json() == []
    for fields in exported():
        assert list(fields) == ["name"]
        assert fields["name"]["value"] == "Checked" and fields["name"]["status"] == "confirmed"


@pytest.mark.parametrize("mode", ["template", "page_first"])
def test_miss_without_ai_keeps_only_the_requested_blank_for_review(mode, name_template, readers, monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", mode)
    monkeypatch.setattr(type_identification, "_score_anchor", lambda *a: 0)
    monkeypatch.setattr(page_pipeline, "read_pages", lambda *a: [])
    monkeypatch.setattr(pipeline, "extract_page_fields", lambda *a: pytest.fail("read unmatched boxes"))
    page = pipeline.process_page(image()[1], 0, name_template)
    assert page.confirmed and not page.result.template_matched
    assert list(page.result.fields) == ["name"]
    assert page.result.fields["name"].value == "" and len(page.field_review_queue_ids) == 1


def test_known_field_keeps_its_base_prompt_and_discards_extra_keys(name_template):
    template = get_latest_template(name_template)
    from scripts.seed_templates import AIR_WAYBILL

    template.fields = [f for f in AIR_WAYBILL.fields if f.id == "currency"]
    reader = page_pipeline.selected_reader(template)
    assert reader.ids == ["currency"]
    assert "currency" in page_reader.build_prompt(reader=reader)
    assert list(page_reader.parse_reply('{"currency":"ABC","carrier":"extra"}', reader.ids)) == ["currency"]


@pytest.mark.parametrize("enabled", [True, False])
def test_matching_box_read_stays_scoped_with_or_without_page_ai(name_template, readers, monkeypatch, enabled):
    from tests.test_batch import ocr_reads_a_name

    monkeypatch.setattr(config, "SELECTIVE_PAGE_READER", enabled)
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "template_path")
    ocr_reads_a_name(monkeypatch)
    page = pipeline.process_page(image()[1], 0, name_template)
    assert page.result.template_matched and list(page.result.fields) == ["name"]
    assert readers == ([["name"]] if enabled else [])
    assert page.result.fields["name"].approval_tier != "auto"


def test_default_mismatch_never_expands_to_the_base_form(name_template, readers, monkeypatch):
    monkeypatch.setattr(config, "SELECTIVE_PAGE_READER", False)
    monkeypatch.setattr(type_identification, "_score_anchor", lambda *a: 0)
    page = pipeline.process_page(image()[1], 0, name_template)
    assert readers == [["name"]] and list(page.result.fields) == ["name"]
    assert not page.result.template_matched and page.result.fields["name"].needs_review
