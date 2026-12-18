"""
The document type is configuration: a made-up second type (a minimal "invoice" with 5 fields) reads through the same pipeline with its own
fields, printed headings, risk levels and page-reader wording, and none of the air waybill's own checks touch it. The air waybill reads exactly
as before. Synthetic pages only (CLAUDE.md): no number measured here means anything.
"""

import hashlib
import io
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

import app.modules.pipeline as pipeline
from app import config
from app.modules import page_pipeline
from app.modules import page_reader as pr
from app.modules.field_grounding import AWB_TOP_POSITION, PageLayout
from app.modules.grounding import PageText
from app.modules.page_reader import PageRead, ReadField
from app.modules.page_tiers import tier_fields
from app.utils.compare import values_agree
from app.modules.template_store import get_latest_template
from app.modules.vlm_reader.engines import EngineSpec
from app.schemas import document_types
from app.schemas.template import TemplateIn
from scripts.seed_templates import AIR_WAYBILL, seed
from tests.layout_fixtures import GOOD_AWB, form, line, page_string

SPECS = [EngineSpec(name=n, kind="openai_compatible", role="page", url="http://x.invalid/v1", model="m") for n in ("page_a", "page_b")]


def _reader(label: str, description: str) -> dict:
    return {"label": label, "description": description}


INVOICE = TemplateIn(
    template_id="test_invoice",
    hints={"base_schema": "test_invoice"},  # this template defines its own document type
    anchors=[{"text": "INVOICE", "bbox": [0.40, 0.020, 0.60, 0.045], "match_threshold": 0.7}],
    fields=[
        {"id": "invoice_number", "label": "Invoice Number", "bbox": [0.58, 0.09, 0.78, 0.11], "data_type": "string", "confidence_floor": 0.6,
         "validation_regex": r"^INV-\d{6}$", "risk": "critical", "aliases": ["invoice no", "invoice number"],
         "reader": _reader("Invoice No.", "the invoice number at the top right, written INV- and six digits")},
        {"id": "invoice_date", "label": "Invoice Date", "bbox": [0.78, 0.09, 0.95, 0.11], "data_type": "string", "confidence_floor": 0.6,
         "validator": "date", "risk": "standard", "aliases": ["invoice date"],
         "reader": _reader("Invoice Date", "the date the invoice was issued, as written")},
        {"id": "seller_name", "label": "Seller", "bbox": [0.06, 0.09, 0.40, 0.11], "data_type": "string", "confidence_floor": 0.6,
         "risk": "free_text", "free_text": True, "multiline": True, "aliases": ["sold by"],  # a block: its cell is wide
         "reader": _reader("Sold By", "the seller's name, the first line of the 'Sold By' box")},
        {"id": "buyer_address", "label": "Buyer Address", "bbox": [0.06, 0.21, 0.40, 0.25], "data_type": "string", "confidence_floor": 0.6,
         "risk": "standard", "free_text": True, "multiline": True, "aliases": ["bill to"],
         "reader": _reader("Bill To", "the buyer's address in the 'Bill To' box, lines joined by one space")},
        {"id": "total_amount", "label": "Total Amount", "bbox": [0.78, 0.81, 0.95, 0.83], "data_type": "string", "confidence_floor": 0.6,
         "validation_regex": r"^\d{1,3}(?:,\d{3})*\.\d{2}$|^\d+(?:\.\d{2})?$", "risk": "critical", "aliases": ["total due", "amount due"],
         "compare_as": "amount",
         "reader": _reader("Total Due", "the amount in the 'Total Due' cell: digits with a decimal point")},
    ],
)
IDS = [f.id for f in INVOICE.fields]
VALUES = {"invoice_number": "INV-204518", "invoice_date": "14 MAR 2026", "seller_name": "NORTHWIND TEST TRADING",
          "buyer_address": "12 PIER LANE TESTVILLE", "total_amount": "165.00"}


def invoice_words(values: dict | None = None) -> list:
    """A made-up invoice page: each heading with its value under it, and a "Tax" cell an air waybill would treat as a caption."""
    v = {**VALUES, **(values or {})}
    words = line("INVOICE", 0.45, 0.030)
    for heading, fid, x, y in (("Sold By", "seller_name", 0.08, 0.080), ("Invoice No.", "invoice_number", 0.60, 0.080),
                               ("Invoice Date", "invoice_date", 0.80, 0.080), ("Bill To", "buyer_address", 0.08, 0.200),
                               ("Total Due", "total_amount", 0.80, 0.800)):
        words += line(heading, x, y) + line(v[fid], x, y + 0.016)
    return words + line("Tax", 0.60, 0.800) + line("15.00", 0.60, 0.816)


@pytest.fixture(scope="module", autouse=True)
def _seeded():
    seed([AIR_WAYBILL, INVOICE])


def _page() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 1100), "white").save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def invoice_page(monkeypatch):
    """Page mode on, the page identified as the invoice template, both page engines reading the same values."""
    version = get_latest_template(INVOICE.template_id).version
    words = invoice_words()
    asked: list[list[str]] = []

    def read_pages(specs, page_bytes, text_layer, reader):
        asked.append(reader.ids)
        fields = {fid: ReadField(value=VALUES.get(fid, ""), source_text=VALUES.get(fid, "")) for fid in reader.ids}
        return [PageRead(fields=dict(fields), ok=True, reason=None, engine=e) for e in ("page_a", "page_b")]

    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(config, "READER_CROP_ENGINE", "off")
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(pipeline, "identify_document_type", lambda *a, **k: SimpleNamespace(
        confirmed=True, reason=None, template_id=INVOICE.template_id, version=version, alignment=None))
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr=page_string(words)))
    monkeypatch.setattr(page_pipeline, "page_words", lambda *a, **k: words)
    monkeypatch.setattr(page_pipeline, "read_pages", read_pages)
    return asked


# ------------------------------------------------------------------------------------------------ the invoice through the same pipeline

def test_an_invoice_is_read_with_its_own_fields_headings_and_risk_levels(invoice_page):
    page = pipeline.process_page(_page(), 0, None)
    assert invoice_page == [IDS]  # the page engines were asked for the invoice's fields, nothing of the air waybill's
    assert page.confirmed and page.reader == "page" and page.result.template_id == INVOICE.template_id
    fields = page.result.fields
    assert set(fields) == set(IDS)
    for fid in ("invoice_number", "invoice_date", "total_amount"):  # validated, read alike by two readers, under their own heading
        assert fields[fid].approval_tier == "auto" and fields[fid].field_associated, (fid, fields[fid].reasons)
    # "Total Amount" is not printed: the field is found under its alias "Total Due"
    assert fields["total_amount"].association["label"] == "total due"
    # Same evidence, different risk: the seller's name is "free_text" (approved without a validator on the strongest evidence); the buyer's
    # address is "standard" free text, so it still needs a validator.
    assert fields["seller_name"].approval_tier == "auto", fields["seller_name"].reasons
    assert fields["buyer_address"].approval_tier != "auto" and "no_validator" in fields["buyer_address"].reasons


def test_an_invoice_value_under_another_heading_is_held(invoice_page, monkeypatch):
    # Both readers took the tax ("Tax 15.00", next to "Total Due 165.00") for the total: on the page, but not under the total's heading.
    monkeypatch.setattr(page_pipeline, "read_pages", lambda specs, b, t, reader: [
        PageRead(fields={fid: ReadField(value={**VALUES, "total_amount": "15.00"}[fid], source_text="") for fid in reader.ids},
                 ok=True, reason=None, engine=e) for e in ("page_a", "page_b")])
    page = pipeline.process_page(_page(), 0, None)
    total = page.result.fields["total_amount"]
    assert total.approval_tier != "auto" and total.field_associated is False


def test_the_page_reader_asks_for_the_invoice_in_its_own_words():
    reader = page_pipeline.reader_fields(get_latest_template(INVOICE.template_id))
    assert reader.ids == IDS and reader.schema_name == "test_invoice_fields" and reader.checks == frozenset()
    prompt = pr.build_prompt(reader=reader)
    assert prompt.startswith("You read one test invoice page") and "air waybill" not in prompt.lower()
    assert '- "total_amount" (Total Due): the amount in the \'Total Due\' cell' in prompt
    assert "air waybill" not in pr.build_skeleton_prompt(reader=reader).lower()
    assert list(pr.build_schema(reader=reader)["properties"]) == IDS
    assert (reader.top, reader.bottom) == (IDS, [])  # no halves split defined: the halves variant reads the whole page once


def test_a_page_read_sends_the_invoice_schema_and_returns_its_fields():
    reader = page_pipeline.reader_fields(get_latest_template(INVOICE.template_id))
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        reply = {fid: {"value": VALUES[fid], "source_text": VALUES[fid]} for fid in IDS}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    r = pr.read_page(_page(), SPECS[0], transport=httpx.MockTransport(handler), reader=reader, normalise=True, halves=True)
    assert r.ok and list(r.fields) == IDS and r.fields["invoice_number"].value == "INV-204518"
    assert len(sent) == 1 and sent[0]["response_format"]["json_schema"]["name"] == "test_invoice_fields"


# ------------------------------------------------------------------------------------------------ the air waybill's own checks stay with it

def test_the_iata_captions_are_attached_to_the_air_waybill_type_only():
    words, fields = invoice_words(), INVOICE.fields
    as_invoice = {label.phrase for label in PageLayout(words, fields, document_types.get("test_invoice")).labels}
    as_waybill = {label.phrase for label in PageLayout(words, fields, document_types.AIR_WAYBILL).labels}
    assert "tax" in as_waybill and "tax" not in as_invoice
    assert {"invoice no", "invoice date", "sold by", "bill to", "total due"} <= as_invoice


def test_the_awb_number_position_rule_is_attached_to_the_air_waybill_type_only():
    words = form(headings={"awb": None}, values={"awb_number": None}) + line(GOOD_AWB, 0.06, 0.030) + line(GOOD_AWB, 0.75, 0.030)
    waybill = PageLayout(words, AIR_WAYBILL.fields, document_types.AIR_WAYBILL).associate("awb_number", GOOD_AWB)
    assert waybill.confirmed and waybill.label == AWB_TOP_POSITION
    other = PageLayout(words, AIR_WAYBILL.fields, document_types.get("test_invoice")).associate("awb_number", GOOD_AWB)
    assert not other.confirmed and other.reason == "label_not_found"


def test_the_awb_number_repair_is_attached_to_the_air_waybill_type_only():
    assert pr.normalise_value("awb_number", "205-8434 0115", document_types.AIR_WAYBILL.checks) == "205-84340115"
    assert pr.normalise_value("awb_number", "205-8434 0115", document_types.get("test_invoice").checks) == "205-8434 0115"


def test_a_template_with_no_reader_settings_is_not_read_by_the_page_engines():
    plain = TemplateIn(**{**INVOICE.model_dump(), "template_id": "plain_form", "hints": {"base_schema": "plain_form"},
                          "fields": [{**f.model_dump(), "reader": None} for f in INVOICE.fields]})
    seed([plain])
    assert page_pipeline.reader_fields(get_latest_template("plain_form")) is None


# ------------------------------------------------------------------------------------------------ settings: stored, kept, filled in

def test_the_settings_survive_a_save_and_load(client):
    created = client.post("/templates", json=INVOICE.model_dump(mode="json") | {"template_id": "invoice_roundtrip"})
    assert created.status_code in (200, 201), created.text
    loaded = client.get("/templates/invoice_roundtrip").json()
    assert loaded["hints"]["base_schema"] == "test_invoice"
    for sent, got in zip(INVOICE.model_dump(mode="json")["fields"], loaded["fields"]):
        keys = ("aliases", "risk", "free_text", "reader", "compare_as")
        assert {k: got[k] for k in keys} == {k: sent[k] for k in keys}


def test_an_air_waybill_field_saved_without_settings_gets_its_document_types():
    bare = {"id": "gross_weight", "label": "Gross Weight", "bbox": [0.2, 0.4, 0.3, 0.5], "data_type": "string", "confidence_floor": 0.6}
    t = TemplateIn(template_id="awb_part", anchors=INVOICE.anchors, fields=[bare, {**bare, "id": "own_field", "label": "Own"}])
    gross, own = t.fields
    assert gross.risk == "critical" and gross.aliases == ["gross weight", "actual gross weight"] and gross.reader.label == "Gross Weight"
    assert own.risk == "standard" and own.aliases is None and own.reader is None and not own.free_text
    kept = TemplateIn(template_id="awb_part", anchors=INVOICE.anchors, fields=[{**bare, "risk": "standard", "aliases": ["weight"]}]).fields[0]
    assert kept.risk == "standard" and kept.aliases == ["weight"]  # a setting saved with the field is never replaced


# ------------------------------------------------------------------------------------------------ the air waybill reads exactly as before

AWB_CRITICAL = {
    "awb_number", "airport_of_departure", "airport_of_destination", "destination_code", "first_carrier_code", "gross_weight",
    "chargeable_weight", "pieces_rcp", "rate_charge", "total_charge", "prepaid_weight_charge", "total_other_charges_agent",
    "total_other_charges_carrier", "total_prepaid", "declared_value_carriage", "declared_value_customs", "currency", "charges_code",
}
AWB_FREE_TEXT_RISK = {
    "shipper_name", "shipper_address", "consignee_name", "consignee_address", "agent_name", "nature_of_goods", "accounting_information",
}
AWB_FREE_TEXT = AWB_FREE_TEXT_RISK | {"carrier", "airport_of_departure", "airport_of_destination", "executed_place"}


def test_the_air_waybill_keeps_its_risk_levels_and_free_text_fields():
    fields = {f.id: f for f in AIR_WAYBILL.fields}
    assert {fid for fid, f in fields.items() if f.risk == "critical"} == AWB_CRITICAL
    assert {fid for fid, f in fields.items() if f.risk == "free_text"} == AWB_FREE_TEXT_RISK
    assert {fid for fid, f in fields.items() if f.free_text} == AWB_FREE_TEXT


def test_the_air_waybill_page_reader_prompt_is_unchanged():
    # sha256 of the prompts as they were written before the document type became configuration
    assert hashlib.sha256(pr.build_prompt().encode()).hexdigest() == "f66c39b163c825c296eb37c83e6baeb85b447f07e9a6b1ce8913ce759612b68c"
    assert hashlib.sha256(pr.build_skeleton_prompt().encode()).hexdigest() == "6e72d65e525b3da3659590001961d211db75e0ac20df785ad15e0552bb169f7b"
    stored = page_pipeline.reader_fields(get_latest_template("air_waybill"))
    assert stored == pr.AWB_READER  # built from the stored air_waybill template, it is the same read
    assert pr.AWB_READER.schema_name == "awb_fields" and pr.TOP_FIELDS[-1] == "accounting_information"


# ------------------------------------------------------------------------------------------------ how two readings are compared

def test_the_invoice_compares_its_amount_as_an_amount_and_its_text_as_text():
    template = get_latest_template(INVOICE.template_id)
    fields = {f.id: f for f in template.fields}
    assert fields["total_amount"].compare_as == "amount" and fields["seller_name"].compare_as == "text"
    words = invoice_words({"total_amount": "1,250.00", "seller_name": "UNIT 1,250 TRADING"})
    primary = {fid: (v, v) for fid, v in {**VALUES, "total_amount": "1,250.00", "seller_name": "UNIT 1,250 TRADING"}.items()}
    second = {**VALUES, "total_amount": "1250", "seller_name": "UNIT 1250 TRADING"}  # the same differences in format, in both fields
    tiers = tier_fields(template, primary, "page_a", {"page_b": second}, PageText(layer="", ocr=page_string(words)),
                        PageLayout(words, template.fields, document_types.get("test_invoice")))
    assert tiers["total_amount"].agreed is True and tiers["total_amount"].tier == "auto", tiers["total_amount"].reasons
    assert tiers["seller_name"].agreed is False and "readers_disagree" in tiers["seller_name"].reasons


def test_compare_as_decides_the_comparison_and_the_scorer_keeps_the_air_waybill_table():
    assert values_agree("total_amount", "1,250.00", "1250", "amount") and not values_agree("total_amount", "1,250.00", "1250", "text")
    # Without a setting (the scorer), a field id compares as the default document type says: the air waybill's amounts as amounts.
    assert values_agree("gross_weight", "1,250.00", "1250") and not values_agree("carrier", "1,250.00", "1250")
    assert {f.id for f in AIR_WAYBILL.fields if f.compare_as == "amount"} == {
        "pieces_rcp", "gross_weight", "chargeable_weight", "rate_charge", "total_charge", "prepaid_weight_charge",
        "total_other_charges_agent", "total_other_charges_carrier", "total_prepaid"}
    assert all(f.compare_as == "text" for f in AIR_WAYBILL.fields if f.compare_as != "amount")
    assert pr.normalise_value("total_amount", "1.250.00", frozenset(), frozenset({"total_amount"})) == "1,250.00"
    assert pr.normalise_value("seller_name", "1.250.00", frozenset(), frozenset({"total_amount"})) == "1.250.00"
