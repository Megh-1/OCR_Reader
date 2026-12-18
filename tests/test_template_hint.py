"""Batches uploaded with a chosen template (type_hint, Stage 6): a page that fails that template's anchors is never silently dropped. It is
marked "no_match" on its result and listed as set aside in Results; page engines read it as any unmatched page, and with
TEMPLATE_HINT_FALLBACK a page the page engines cannot read is identified again as if no template had been chosen. Synthetic pages only."""

import io
from types import SimpleNamespace

import pytest
from PIL import Image

import app.modules.pipeline as pipeline
from app import config
from app.modules import page_pipeline
from app.modules.grounding import PageText
from app.modules.page_reader import FIELD_IDS, PageRead, ReadField
from app.modules.template_store import get_latest_template
from app.modules.vlm_reader.engines import EngineSpec
from scripts.seed_templates import AIR_WAYBILL, seed
from tests.layout_fixtures import form

SPECS = [EngineSpec(name=n, kind="openai_compatible", role="page", url="http://x.invalid/v1", model="m") for n in ("page_a", "page_b")]
HINT = "air_waybill"


@pytest.fixture(scope="module", autouse=True)
def _seeded():
    seed([AIR_WAYBILL])


def _page() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 1100), "white").save(buf, "PNG")
    return buf.getvalue()


def _identify(matches_hint: bool):
    """The chosen template's anchors pass only when `matches_hint`; with no hint, auto-detection finds air_waybill."""
    version = get_latest_template("air_waybill").version
    seen = []

    def identify(image, type_hint=None):
        seen.append(type_hint)
        if type_hint is not None and not matches_hint:
            return SimpleNamespace(confirmed=False, reason="no_match", template_id=None, version=None, alignment=None)
        return SimpleNamespace(confirmed=True, reason=None, template_id="air_waybill", version=version, alignment=None)

    return identify, seen


@pytest.fixture()
def engines(monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr="waybill"))
    monkeypatch.setattr(page_pipeline, "page_words", lambda *a, **k: form())
    fields = {fid: ReadField(value="", source_text="") for fid in FIELD_IDS}
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, *_reader: [PageRead(fields=fields, ok=True, reason=None, engine=e) for e in ("page_a", "page_b")])


def test_a_page_that_fails_the_chosen_template_is_read_by_the_page_engines_and_marked(engines, monkeypatch):
    identify, _ = _identify(matches_hint=False)
    monkeypatch.setattr(pipeline, "identify_document_type", identify)
    page = pipeline.process_page(_page(), 0, HINT)
    assert page.confirmed and page.reader == "page" and page.result.template_matched is False
    meta = _meta(page.extraction_result_id)
    assert meta["template_hint"] == {"requested": HINT, "status": "no_match"}


def test_a_page_that_matches_the_chosen_template_is_marked_matched(engines, monkeypatch):
    identify, _ = _identify(matches_hint=True)
    monkeypatch.setattr(pipeline, "identify_document_type", identify)
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "off")
    page = pipeline.process_page(_page(), 0, HINT)
    assert _meta(page.extraction_result_id)["template_hint"] == {"requested": HINT, "status": "matched"}


def test_without_page_engines_it_is_refused_as_before_unless_the_fallback_is_on(monkeypatch):
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", [])  # page mode off
    monkeypatch.setattr(config, "TEMPLATE_HINT_FALLBACK", False)  # on by default since configuration B
    identify, seen = _identify(matches_hint=False)
    monkeypatch.setattr(pipeline, "identify_document_type", identify)
    refused = pipeline.process_page(_page(), 0, HINT)
    assert not refused.confirmed and refused.reason == "no_match" and seen == [HINT]

    monkeypatch.setattr(config, "TEMPLATE_HINT_FALLBACK", True)
    seen.clear()
    read = pipeline.process_page(_page(), 0, HINT)
    assert seen == [HINT, None]  # identified again, as if no template had been chosen
    assert read.confirmed and read.result.template_id == "air_waybill"
    assert _meta(read.extraction_result_id)["template_hint"] == {"requested": HINT, "status": "no_match"}


def test_a_mixed_batch_lists_only_the_unmatched_page_as_set_aside(engines, monkeypatch, client):
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "off")
    identify, _ = _identify(matches_hint=True)
    monkeypatch.setattr(pipeline, "identify_document_type", identify)
    matched = pipeline.process_page(_page(), 0, HINT).extraction_result_id
    identify, _ = _identify(matches_hint=False)
    monkeypatch.setattr(pipeline, "identify_document_type", identify)
    unmatched = pipeline.process_page(_page(), 1, HINT).extraction_result_id
    plain = pipeline.process_page(_page(), 2, None).extraction_result_id  # no template chosen: never set aside

    aside = {r["id"]: r for r in client.get("/results", params={"set_aside": "true", "limit": 200}).json()}
    rest = {r["id"]: r for r in client.get("/results", params={"set_aside": "false", "limit": 200}).json()}
    assert unmatched in aside and matched not in aside and plain not in aside
    assert matched in rest and plain in rest and unmatched not in rest
    assert aside[unmatched]["set_aside"] is True and aside[unmatched]["template_hint"]["requested"] == HINT
    everything = {r["id"]: r for r in client.get("/results", params={"limit": 200}).json()}
    assert everything[plain]["template_hint"] is None and everything[plain]["set_aside"] is False


def _meta(result_id: int) -> dict:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.extraction_result import ExtractionResultRecord

    with SessionLocal() as session:
        return session.scalar(select(ExtractionResultRecord.page_meta).where(ExtractionResultRecord.id == result_id))
