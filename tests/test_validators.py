"""Reusable validator types (app/modules/validators.py), the air waybill's format rules, and what they do to approval. Synthetic values
and layouts only; the airport list is the bundled public one."""

import re
from pathlib import Path

import pytest

from app.modules import airports, validators
from app.modules.field_extraction import FieldExtractionResult
from app.modules.field_grounding import PageLayout
from app.modules.grounding import PageText
from app.modules.page_tiers import tier_fields
from app.modules.validation import validate_fields
from scripts import seed_templates as st
from scripts.seed_templates import AIR_WAYBILL
from tests.layout_fixtures import form, line, page_string

# ------------------------------------------------------------------------------------------------ the types themselves

VALID = {
    "iata_airport": ["DXB", "DUBAI", "Dubai International Airport", "BANGALORE (BLR)", "dubai"],
    "date": ["14MAR2025", "14 MAR 25", "14-Mar-2025", "14/03/2025", "03/14/2025", "14.03.2025", "2025-03-14", "March 14, 2025",
             "JAN 29,2025", "January 29, 2025"],
    "amount_or_nvd": ["NVD", "N.V.D.", "NCV", "N.C.V.", "NVC", "N.V.C.", "1,000.00", "2500", "2500.5"],
    "hs_code": ["6109.10", "610910", "61091000", "6109.10.00.10", "6109101000"],
}
INVALID = {
    "iata_airport": ["DUBAI, UAE", "XQX", "DX", "(ZZZ) NOWHERE", "12345", "INTERNATIONAL", ""],
    "date": ["31/31/2025", "30 FEB 2025", "14MAR1899", "14/03", "yesterday", "2025", ""],
    "amount_or_nvd": ["NV", "NVX", "N/A", "ABC", "1,00", "1.234", "-5", ""],
    "hs_code": ["6109", "61091010000", "6109..10", ".610910", "6109.10A", "HS 6109.10", ""],
}


@pytest.mark.parametrize("name", sorted(validators.VALIDATORS))
def test_every_validator_type_passes_printed_forms_and_fails_garbage(name):
    assert [v for v in VALID[name] if not validators.passes(name, v)] == []
    assert [v for v in INVALID[name] if validators.passes(name, v)] == []


def test_the_validator_types_know_no_document_or_field():
    source = Path(validators.__file__).read_text(encoding="utf-8")
    # "hs_code" is a type name as well as a field name; no other field id may appear
    assert not [f.id for f in AIR_WAYBILL.fields if f.id in source and f.id not in validators.VALIDATORS]


def test_a_partial_airport_name_is_not_an_airport():
    assert airports.resolve("DUBAI") and airports.resolve("DUBAI, UAE") is None and airports.resolve("DUB") is None


def test_the_airport_list_names_its_source_and_licence():
    head = airports.LIST_PATH.read_text(encoding="utf-8").splitlines()[:4]
    assert any("OurAirports" in h for h in head) and any("public domain" in h.lower() for h in head)


# ------------------------------------------------------------------------------------------------ the air waybill's format rules

PATTERNS = {
    "FLIGHT_DATE": (["EK123/14", "EK0123/14MAR", "EK123 /14", "EK 0123 14/03/2025", "6E1234/03", "QR8516/05", "EK0999/27FEB"],
                    ["EKO999/27FEB", "EK12345/14", "EK123/32", "EK123", "123/14", "EK123/14XYZ", "UAE123/14", "EK 0123 14/13/2025"]),
    "AIRPORT_NAME": (["DUBAI", "DUBAI, UAE", "BANGALORE (BLR)", "DAR-ES-SALAAM", "ST. LOUIS", "N'DJAMENA"],
                     ["12345", "DX", "DUBAI 123", "", "(BLR)1"]),
    "AGENT_IATA_CODE": (["14-3 4567", "14-3-4567", "14-3 4567 8901", "14-3 4567 890 1", "14-3 4567/0001", "1434567", "14/03/4567"],
                        ["12/13/2025", "14-3", "ABC1234", "14-3 4567 ABCD", "1", "14-33-4567"]),
    "RATE_CLASS": (["M", "N", "Q", "C"], ["A", "Z", "MN", "m", ""]),
}


@pytest.mark.parametrize("name", sorted(PATTERNS))
def test_each_awb_format_rule_takes_printed_forms_and_rejects_garbage(name):
    pattern = getattr(st, name)
    ok, bad = PATTERNS[name]
    assert [v for v in ok if not re.fullmatch(pattern, v)] == []
    assert [v for v in bad if re.fullmatch(pattern, v)] == []


def _validated(values: dict[str, str]):
    extractions = {
        f.id: FieldExtractionResult(field_id=f.id, raw_text=values.get(f.id, ""), word_confidences=[], aggregate_confidence=99.0, psm_used=7)
        for f in AIR_WAYBILL.fields
    }
    return validate_fields(AIR_WAYBILL, extractions)


def test_a_failed_validator_is_a_rule_finding_on_the_field():
    s = _validated({"destination_code": "XQX", "executed_date": "30 FEB 2025", "hs_code": "6109", "declared_value_customs": "N/A"})
    assert "airport_not_listed" in s.flagged["destination_code"].reasons
    assert "date_invalid" in s.flagged["executed_date"].reasons
    assert "hs_code_invalid" in s.flagged["hs_code"].reasons
    assert "amount_or_nvd_invalid" in s.flagged["declared_value_customs"].reasons


def test_destination_code_and_airport_of_destination_must_name_the_same_place():
    same = _validated({"destination_code": "DXB", "airport_of_destination": "DUBAI"})
    assert next(o for o in same.checks if o.check_id == "destination_code_matches_airport").status == "passed"
    other = _validated({"destination_code": "DXB", "airport_of_destination": "BANGALORE (BLR)"})
    assert next(o for o in other.checks if o.check_id == "destination_code_matches_airport").status == "failed"
    assert "destination_code" in other.flagged and "airport_of_destination" in other.flagged  # both fail


# ------------------------------------------------------------------------------------------------ approval on a synthetic page

ROUTING = line("To", 0.08, 0.300) + line("By First Carrier", 0.13, 0.300) + line("Airport of Destination", 0.40, 0.300)


def _tiers(primary: dict, words):
    return tier_fields(
        AIR_WAYBILL, {fid: (v, v) for fid, v in primary.items()}, "p1", {"p2": dict(primary)},
        PageText(layer="", ocr=page_string(words)), PageLayout(words, AIR_WAYBILL.fields),
    )


def test_a_valid_code_under_its_own_heading_is_approved():
    words = form() + ROUTING + line("DXB", 0.08, 0.316)
    t = _tiers({"destination_code": "DXB"}, words)["destination_code"]
    assert t.tier == "auto", t.reasons


def test_an_invalid_code_is_held():
    words = form() + ROUTING + line("XQX", 0.08, 0.316)
    t = _tiers({"destination_code": "XQX"}, words)["destination_code"]
    assert t.tier == "review" and "airport_not_listed" in t.reasons


def test_a_valid_code_under_another_fields_heading_is_held():
    words = form() + ROUTING + line("DXB", 0.40, 0.316)  # printed under "Airport of Destination", read as the destination code
    t = _tiers({"destination_code": "DXB"}, words)["destination_code"]
    assert t.grounded and t.agreed is True and t.field_associated is False and t.tier == "spot_check"
    assert "value_in_another_field" in t.reasons


def test_a_declared_value_and_an_hs_code_are_approved_only_when_valid():
    words = form() + line("Declared Value for Carriage", 0.40, 0.250) + line("NVD", 0.40, 0.266) \
        + line("HS-CODE:", 0.76, 0.520) + line("6109.10", 0.76, 0.536)
    t = _tiers({"declared_value_carriage": "NVD", "hs_code": "6109.10"}, words)
    assert t["declared_value_carriage"].tier == "auto" and t["hs_code"].tier == "auto"
    words_bad = form() + line("HS-CODE:", 0.76, 0.520) + line("6109", 0.76, 0.536)
    assert _tiers({"hs_code": "6109"}, words_bad)["hs_code"].tier == "review"


# ------------------------------------------------------------------------------------------------ comparing two readers by kind

SAME = [
    ("text", '"ACCOUNT TEST NOTE"', "ACCOUNT TEST NOTE"),           # punctuation
    ("text", "Account  Test  Note", "ACCOUNT TEST NOTE"),             # case and spaces
    ("date", "March 14,2025", "March 14, 2025"),
    ("date", "14 MAR 2025", "14/03/2025"),
    ("date", "14-Mar-25", "2025-03-14"),
    ("amount", "7.500", "7.500 KG"),                             # a unit
    ("amount", "2,345.00", "02345"),                             # thousands separator, leading zero, trailing decimal zeros
    ("amount", "N.V.D.", "NVD"),
    ("airport", "DUBAI, UAE", "dubai uae"),
]
DIFFERENT = [
    ("amount", "125", "128"),                                    # one character: a different value
    ("amount", "NVD", "NCV"),
    ("amount", "7.500", "7.501"),
    ("text", "CORP", "CORPORATION"),                             # an abbreviation is not formatting
    ("text", "ACCOUNT TEST NOTE EAP", "�ACCOUNT TEST NOTE� EAP"),  # an unreadable character could be anything
    ("text", "176-0648", "176-06480751"),                     # a truncated number (synthetic AWB)
    ("date", "03/04/2025", "04/03/2025"),                        # day and month could be swapped: only the same digits agree
    ("date", "14 MAR 2025", "15 MAR 2025"),
    ("airport", "DXB", "DWC"),
]


@pytest.mark.parametrize("kind, a, b", SAME)
def test_a_formatting_difference_is_the_same_value(kind, a, b):
    assert validators.same_after_normalising(kind, a, b)


@pytest.mark.parametrize("kind, a, b", DIFFERENT)
def test_a_real_difference_stays_a_difference(kind, a, b):
    assert not validators.same_after_normalising(kind, a, b)


def test_the_comparison_kind_follows_the_validator_type():
    assert validators.comparison_kind("date") == "date" and validators.comparison_kind("amount_or_nvd") == "amount"
    assert validators.comparison_kind("iata_airport") == "airport" and validators.comparison_kind(None, "amount") == "amount"
    assert validators.comparison_kind(None) == "text" and validators.comparison_kind("hs_code") == "text"
    assert validators.comparison_kind(None, "code") == "code" and validators.comparison_kind("date", "amount") == "date"  # the validator decides
    assert validators.same_after_normalising("code", "EK 0999", "ek-0999") and not validators.same_after_normalising("code", "EK0999", "EK0998")


def _two_readers(field_id: str, primary: str, second: str, words):
    return tier_fields(
        AIR_WAYBILL, {field_id: (primary, primary)}, "p1", {"p2": {field_id: second}},
        PageText(layer="", ocr=page_string(words)), PageLayout(words, AIR_WAYBILL.fields),
    )[field_id]


def test_readers_differing_only_in_a_unit_agree_and_the_printed_value_is_kept():
    t = _two_readers("gross_weight", "250.0", "250.0 KG", form())
    assert t.agreed is True and t.tier == "auto" and t.value == "250.0"


def test_readers_one_digit_apart_still_disagree():
    t = _two_readers("gross_weight", "250.0", "258.0", form())
    assert t.agreed is False and t.tier == "review" and t.reasons == ["readers_disagree"]


def test_free_text_differing_only_in_quotes_agrees_and_keeps_the_quotes():
    words = form() + line("Accounting Information", 0.40, 0.250) + line('"ACCOUNT TEST NOTE"', 0.40, 0.266)
    t = _two_readers("accounting_information", '"ACCOUNT TEST NOTE"', "ACCOUNT TEST NOTE", words)
    assert t.agreed is True and t.value == '"ACCOUNT TEST NOTE"'
