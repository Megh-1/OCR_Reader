"""
IATA airport codes, airport names and cities from the bundled OurAirports list (app/reference/iata_airports.csv: public domain,
source and download date in its header). Pure lookups; the list is read once.

A printed airport is recognised only by an exact match: a three-letter code that is on the list, a bracketed code on the list
("DUBAI (DXB)"), or a whole name that, after normalising case, punctuation and spaces, is exactly a listed airport name or city.
"DUBAI, UAE" is not "Dubai": a partial match is not a match.
"""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

LIST_PATH = Path(__file__).resolve().parent.parent / "reference" / "iata_airports.csv"
_CODE = re.compile(r"^[A-Z]{3}$")
_BRACKETED = re.compile(r"\(\s*([A-Za-z]{3})\s*\)")


def normalise(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]|_", " ", text.casefold()).split())


@lru_cache(maxsize=1)
def _table() -> tuple[dict[str, tuple[str, str]], dict[str, frozenset[str]]]:
    """({code: (normalised airport name, normalised city)}, {normalised airport name or city: codes})."""
    codes: dict[str, tuple[str, str]] = {}
    names: dict[str, set[str]] = {}
    with LIST_PATH.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(line for line in fh if not line.startswith("#")):
            # The list sometimes adds where in the city the airport is: "Paris (Roissy-en-France, Val-d'Oise)" is the city "Paris".
            code, name, city = row["iata_code"], normalise(row["name"]), normalise(row["municipality"].split("(")[0])
            codes[code] = (name, city)
            for key in (name, city):
                if key:
                    names.setdefault(key, set()).add(code)
    return codes, {k: frozenset(v) for k, v in names.items()}


def is_code(text: str) -> bool:
    """A three-letter IATA code (upper case, as printed) that is on the list."""
    value = text.strip()
    return bool(_CODE.match(value)) and value in _table()[0]


def resolve(text: str) -> Optional[frozenset[str]]:
    """The airports a printed airport field names: a bracketed code on the list, or every airport whose name or city is exactly the
    whole normalised text. None when it names none (including a bracketed code that is not on the list)."""
    codes, names = _table()
    bracketed = _BRACKETED.findall(text)
    if bracketed:
        found = frozenset(c.upper() for c in bracketed if c.upper() in codes)
        return found if len(found) == 1 else None
    key = normalise(text)
    return names.get(key) if key else None


def same_place(code: str, printed: str) -> Optional[bool]:
    """Whether a destination code and a printed airport name are the same airport or the same city. None when either cannot be
    resolved (that is each field's own validator to report)."""
    codes, _names = _table()
    value = code.strip()
    places = resolve(printed)
    if value not in codes or not places:
        return None
    if value in places:
        return True
    city = codes[value][1]
    return bool(city) and any(codes[c][1] == city for c in places)
