"""
A made-up air waybill as words with positions, for the field-grounding and tier tests: headings where an IATA form prints them and
synthetic values under them. ONLY for unit tests (CLAUDE.md): no number measured on it means anything.
"""

from __future__ import annotations

CHAR_W, HEIGHT, SPACE = 0.0075, 0.010, 0.005
GOOD_AWB = "176-06480751"  # synthetic, passes the IATA mod-7 check

HEADINGS = {
    "awb": ("Air Waybill Number", 0.70, 0.020),
    "carrier": ("Issued by", 0.55, 0.070),
    "shipper": ("Shipper's Name and Address", 0.08, 0.050),
    "pieces": ("No. of Pieces", 0.08, 0.450),
    "gross": ("Gross Weight", 0.21, 0.450),
    "chargeable": ("Chargeable Weight", 0.35, 0.450),
    "rate": ("Rate / Charge", 0.53, 0.450),
    "total": ("Total", 0.67, 0.450),
    "goods": ("Nature and Quantity of Goods", 0.76, 0.450),
    "total_prepaid": ("Total Prepaid", 0.08, 0.880),
}
VALUES = {
    "awb_number": (GOOD_AWB, 0.70, 0.036),
    "carrier": ("Emirates", 0.55, 0.086),
    "shipper_name": ("ACME TEST EXPORTS", 0.08, 0.066),
    "shipper_address": ("99 HARBOUR ROAD", 0.08, 0.082),
    "shipper_address_2": ("TESTCITY NOWHERE", 0.08, 0.098),
    "pieces_rcp": ("10", 0.09, 0.470),
    "gross_weight": ("250.0", 0.22, 0.470),
    "chargeable_weight": ("300.0", 0.36, 0.470),
    "rate_charge": ("2.50", 0.54, 0.470),
    "total_charge": ("750.00", 0.67, 0.470),
    "nature_of_goods": ("SPARE PARTS", 0.76, 0.470),
    "total_prepaid": ("812.00", 0.08, 0.896),
}


def line(text: str, x: float, y: float) -> list[tuple[str, tuple[float, float, float, float]]]:
    words = []
    for token in text.split():
        width = CHAR_W * len(token)
        words.append((token, (x, y, x + width, y + HEIGHT)))
        x += width + SPACE
    return words


def form(values: dict | None = None, headings: dict | None = None) -> list:
    """The form's words. `values` / `headings` replace entries by key; a value of None leaves it off the page."""
    out = []
    for table, change in ((HEADINGS, headings or {}), (VALUES, values or {})):
        for key, entry in {**table, **change}.items():
            if entry is not None:
                out.extend(line(*entry))
    return out


def page_string(words) -> str:
    """The same page as plain lower-case text, for grounding.PageText."""
    return " ".join(w for w, _ in words).lower()
