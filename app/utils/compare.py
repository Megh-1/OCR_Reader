"""How two readings of one field are compared (the sprint's scorer and the agreement check use exactly this, so a number and a tier mean the same).

strip, collapse whitespace, case-insensitive; a field compared as an amount (its `compare_as` setting, app/schemas/document_types.py) is
compared as a number after removing thousands commas (1,234.00 == 1234); hs_code / invoice_reference ignore a leading printed label.
Nothing else is forgiven. Without a `compare_as`, the default document type's setting for that field id is used (the scorer's case).
"""

from __future__ import annotations

import re

from app.schemas import document_types

_LEADING_LABEL = {
    "hs_code": re.compile(r"^\s*HS\s*CODE\s*(NO\.?)?\s*:?\s*", re.I),
    "invoice_reference": re.compile(r"^\s*INV(OICE)?\s*(NO\.?)?\s*:?\s*", re.I),
}
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def normalise(field_id: str, value) -> str:
    text = "" if value is None else str(value)
    label = _LEADING_LABEL.get(field_id)
    if label:
        text = label.sub("", text)
    return " ".join(text.strip().lower().split())


def compares_as(field_id: str, compare_as: str | None = None) -> str:
    return compare_as or document_types.field_settings(None, field_id).compare_as


def values_agree(field_id: str, a, b, compare_as: str | None = None) -> bool:
    x, y = normalise(field_id, a), normalise(field_id, b)
    if x == y:
        return True
    if compares_as(field_id, compare_as) == "amount":
        x2, y2 = x.replace(",", ""), y.replace(",", "")
        if _NUMBER.match(x2) and _NUMBER.match(y2):
            return float(x2) == float(y2)
    return False
