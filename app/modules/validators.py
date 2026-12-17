"""
Reusable validator types. A template field names one (`TemplateField.validator`); nothing here knows which document or field uses it,
so an invoice schema can use the same types as the air waybill.

Every type can fail: it returns False for anything it does not recognise, never "cannot judge". A failure is a rule finding on the
field (it goes to review), and a field with a validator type counts as having a deterministic validator for automatic approval
(app/modules/eligibility.py).

  iata_airport   a three-letter IATA code on the bundled airport list, a name with a bracketed listed code ("BANGALORE (BLR)"), or a
                 whole name that is exactly a listed airport name or city after normalising case, punctuation and spaces
                 (app/modules/airports.py). Partial names fail.
  date           a date as printed on trade documents that exists on the calendar: 14MAR2025, 14 MAR 25, 14-MAR-2025, 14/03/2025,
                 14.03.2025, 2025-03-14, March 14, 2025. A numeric day/month order cannot be known from the text, so 03/04/2025 passes
                 if either reading is a real date; 31/31/2025, 30 FEB 2025 and years outside 1990-2099 fail.
  amount_or_nvd  "No Value Declared" / "No Commercial Value" / "No Value for Customs" (NVD, N.V.D., NCV, N.C.V., NVC, N.V.C.) or an
                 amount (1,000.00 / 2500 / 2500.5).
  hs_code        a Harmonized System code: digits and dots only, 6 to 10 digits, no leading, trailing or doubled dot.
"""

from __future__ import annotations

import datetime
import re
from typing import Callable

from app.modules import airports

_MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), start=1)}
_MON = r"(JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUNE?|JULY?|AUG(?:UST)?|SEP(?:T(?:EMBER)?)?|OCT(?:OBER)?|NOV(?:EMBER)?|DEC(?:EMBER)?)"
_DATE_FORMS = (
    (re.compile(rf"^(\d{{1,2}})[\s\-./]?{_MON}[\s\-./,]*(\d{{4}}|\d{{2}})$"), "d m y"),
    (re.compile(rf"^{_MON}\.?\s*(\d{{1,2}})(?:ST|ND|RD|TH)?,?\s*(\d{{4}})$"), "m d y"),
    (re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})$"), "n n y"),
    (re.compile(r"^(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})$"), "y m d"),
)
_AMOUNT_OR_NVD = re.compile(r"^(?:N\.? ?V\.? ?D\.?|N\.? ?C\.? ?V\.?|N\.? ?V\.? ?C\.?|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)$")
_HS_CODE = re.compile(r"^(?=(?:\.?\d){6,10}$)\d+(?:\.\d+)*$")


def _real(year: int, month: int, day: int) -> bool:
    if not 1990 <= year <= 2099:
        return False
    try:
        datetime.date(year, month, day)
        return True
    except ValueError:
        return False


def _year(text: str) -> int:
    return int(text) + 2000 if len(text) == 2 else int(text)


def is_date(value: str) -> bool:
    text = " ".join(value.upper().split())
    for pattern, order in _DATE_FORMS:
        m = pattern.match(text)
        if not m:
            continue
        a, b, c = m.groups()
        if order == "d m y":
            return _real(_year(c), _MONTHS[b[:3]], int(a))
        if order == "m d y":
            return _real(int(c), _MONTHS[a[:3]], int(b))
        if order == "y m d":
            return _real(int(a), int(b), int(c))
        return _real(_year(c), int(b), int(a)) or _real(_year(c), int(a), int(b))
    return False


def is_iata_airport(value: str) -> bool:
    return airports.is_code(value) or airports.resolve(value) is not None


def is_amount_or_nvd(value: str) -> bool:
    return bool(_AMOUNT_OR_NVD.match(" ".join(value.upper().split())))


def is_hs_code(value: str) -> bool:
    return bool(_HS_CODE.match(value.strip()))


# name -> (check, the finding a failure puts on the field)
VALIDATORS: dict[str, tuple[Callable[[str], bool], str]] = {
    "iata_airport": (is_iata_airport, "airport_not_listed"),
    "date": (is_date, "date_invalid"),
    "amount_or_nvd": (is_amount_or_nvd, "amount_or_nvd_invalid"),
    "hs_code": (is_hs_code, "hs_code_invalid"),
}


def passes(name: str, value: str) -> bool:
    return VALIDATORS[name][0](value.strip())


def finding(name: str) -> str:
    return VALIDATORS[name][1]


# ------------------------------------------------------------------------------------------------ comparing two readers

# Whether two readers gave the same value is decided on a normalised form, by the kind of value. Normalisation is for this comparison
# only: the value kept is the one printed. Nothing here is fuzzy: a different digit, letter or word is a different value.
#
#   date     the calendar date (14 MAR 2025 = 14/03/2025 = 2025-03-14). A numeric date whose day and month could be swapped
#            compares on its digits only, so 03/04/2025 and 04/03/2025 stay different.
#   amount   the number, without thousands separators, leading zeros, trailing decimal zeros or a weight unit after it
#            (5.000 KG = 5 = 5.0); NVD, NCV, NVC with or without dots compare as themselves.
#   airport  upper case, punctuation and spaces dropped (as airports.normalise).
#   code     upper case with every space and punctuation mark dropped (EK 0999 = EK-0999 = ek0999); letters and digits must match.
#   text     case, runs of spaces and punctuation (Unicode category P) dropped. Symbols are kept: an unreadable "�" is not punctuation.
COMPARISON_KINDS = ("date", "amount", "airport", "code", "text")
_UNIT = re.compile(r"\s*(?:KGS?|K|LBS?|L)\.?$")
_NUMBER = re.compile(r"^(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$|^\.\d+$")
_NO_VALUE = re.compile(r"^N\.?\s?([VC])\.?\s?([DVC])\.?$")


def _date_key(value: str) -> str:
    text = " ".join(value.upper().split())
    for pattern, order in _DATE_FORMS:
        m = pattern.match(text)
        if not m:
            continue
        a, b, c = m.groups()
        if order == "d m y":
            ymd = (_year(c), _MONTHS[b[:3]], int(a))
        elif order == "m d y":
            ymd = (int(c), _MONTHS[a[:3]], int(b))
        elif order == "y m d":
            ymd = (int(a), int(b), int(c))
        else:
            day_first, month_first = (_year(c), int(b), int(a)), (_year(c), int(a), int(b))
            real = [d for d in (day_first, month_first) if _real(*d)]
            if len(real) == 2 and day_first != month_first:
                return f"numeric:{int(a)}/{int(b)}/{_year(c)}"  # order unknowable: only the same digits agree
            ymd = real[0] if real else day_first
        return f"{ymd[0]:04d}-{ymd[1]:02d}-{ymd[2]:02d}" if _real(*ymd) else f"invalid:{text}"
    return f"text:{text}"


def _amount_key(value: str) -> str:
    import decimal

    text = _UNIT.sub("", " ".join(value.upper().split()))
    no_value = _NO_VALUE.match(text)
    if no_value:
        return "N" + no_value.group(1) + no_value.group(2)
    if not _NUMBER.match(text):
        return f"text:{text}"
    return format(decimal.Decimal(text.replace(",", "")).normalize(), "f")


def _text_key(value: str) -> str:
    import unicodedata

    kept = "".join(" " if unicodedata.category(ch).startswith("P") else ch for ch in value.casefold())
    return " ".join(kept.split())


def comparable(kind: str, value: str) -> str:
    """`value` in the form two readers are compared on (see above). Never shown or stored as the field's value."""
    if kind == "date":
        return _date_key(value)
    if kind == "amount":
        return _amount_key(value)
    if kind == "airport":
        return airports.normalise(value).upper()
    if kind == "code":
        return _text_key(value).replace(" ", "").upper()
    return _text_key(value)


def same_after_normalising(kind: str, a: str, b: str) -> bool:
    return bool(a.strip()) and bool(b.strip()) and comparable(kind, a) == comparable(kind, b)


def comparison_kind(validator: str | None, compare_as: str = "text") -> str:
    """The comparison for a field: by its validator type when that names one, else by its `compare_as` setting (amount, date, code, text)."""
    return {"date": "date", "amount_or_nvd": "amount", "iata_airport": "airport"}.get(validator or "", compare_as or "text")
