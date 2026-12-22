"""scripts/gen_field_dictionary.py: every field has an invented example that passes its own rules, and the label-rules table parses."""

from __future__ import annotations

import pytest

from app.schemas import document_types
from scripts import gen_field_dictionary as gen

SAMPLE = """| Field | Rule | Example (made up) |
|---|---|---|
| `flight_date` | The first leg only | `XY848/30` |
| `hs_code` | Every tariff code | `1234.56` |
| every field | Keep the printed characters | `"X"` |

**Open question.** Which leg is meant?
It depends.

## In the app
"""


def test_every_field_has_an_example_that_passes_its_own_rules():
    text = gen.build(label_rules_ref=None)  # refuses to build when an example fails its format rule, validator or check digit
    for fid in document_types.AIR_WAYBILL.fields:
        assert f"| `{fid}` |" in text
    assert len(document_types.AIR_WAYBILL.fields) == len(gen.EXAMPLES) == 33


def test_label_rules_table_is_parsed():
    per_field, general, question = gen.parse_label_rules(SAMPLE)
    assert per_field == {"flight_date": "The first leg only", "hs_code": "Every tariff code"}
    assert general == "Keep the printed characters"
    assert question == "Which leg is meant? It depends."



# The structure of docs/label-rules.md at PR #17's head, with made-up content: default goods rules in the introduction, the experimental ones as table
# rows, and the two paragraphs on how the app treats them.
GOODS = """# Label rules

Configuration C keeps the old goods contract. Read the description separately from the tariff code and invoice reference.
Read a single HS code. Do not silently reduce an unexpected list to one code.

The first two rows below describe a separate experimental output contract. To measure it, enable both
`LABEL_RULES=1` and `EXPAND_GOODS_CELL=1`.

| Field | Rule | Example (made up) |
|---|---|---|
| `nature_of_goods` | All the text of the goods column, joined by one space | `WIDGETS HS CODE 1234.56 DIMS 1x2x3/1` |
| `hs_code` | Every tariff code, each once, separated by a comma and a space | `1234.56, 7890.12` |
| `flight_date` | The first leg only | `XY848/30` |
| every field | Keep the printed characters | `"X"` |

## In the app

With label rules enabled and expansion off, several distinct marked codes
need a human choice.

In expanded mode the template returns the full goods cell. A person checks every reading.
"""


def _row(text: str, fid: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(f"| `{fid}` |"))


def test_goods_contract_is_parsed():
    goods = gen.parse_goods_contract(GOODS)
    assert goods["default"]["nature_of_goods"] == "Read the description separately from the tariff code and invoice reference."
    assert goods["default"]["hs_code"] == "Read a single HS code. Do not silently reduce an unexpected list to one code."
    assert goods["experimental"]["hs_code"] == ("Every tariff code, each once, separated by a comma and a space", "1234.56, 7890.12")
    assert goods["expansion_off"].startswith("With label rules enabled and expansion off, several distinct marked codes need")
    assert goods["expanded"].startswith("In expanded mode")


def test_a_label_rules_file_from_before_expansion_has_no_goods_contract():
    assert gen.parse_goods_contract(None) is None
    assert gen.parse_goods_contract("| Field | Rule |\n|---|---|\n| `hs_code` | Every tariff code |\n") is None


def test_the_dictionary_shows_the_default_goods_contract_and_the_experimental_one_apart(monkeypatch):
    monkeypatch.setattr(gen, "read_label_rules", lambda ref: (GOODS, "a test"))
    text = gen.build()
    goods_row, hs_row = _row(text, "nature_of_goods"), _row(text, "hs_code")
    # default first, the experimental one marked as such, with its switch
    assert goods_row.index("**Default:** Read the description separately") < goods_row.index("**Experimental (`EXPAND_GOODS_CELL=1`):** All the text")
    assert hs_row.index("**Default:** Read a single HS code") < hs_row.index("**Experimental (`EXPAND_GOODS_CELL=1`):** Every tariff code")
    assert "Experimental example: `1234.56, 7890.12`" in hs_row
    # the invented example of the field is the default contract's: a description alone, one code
    assert goods_row.rstrip().endswith("| `WIDGETS` |") and hs_row.rstrip().endswith("| `1234.56` |")
    assert "## Goods fields: default and experimental contract" in text
    assert "By default `nature_of_goods` is the description only and `hs_code` is a single code." in text
    # the client decision names both contracts and the switch
    decision = next(line for line in text.splitlines() if line.startswith("7. "))
    assert "EXPAND_GOODS_CELL=1" in decision and "description only" in decision and "single code" in decision


def test_a_label_rules_file_that_lost_the_goods_structure_stops_the_script(monkeypatch):
    broken = GOODS.replace("Read a single HS code. Do not silently reduce an unexpected list to one code.", "")
    monkeypatch.setattr(gen, "read_label_rules", lambda ref: (broken, "a test"))
    with pytest.raises(SystemExit, match="no longer has the goods contract"):
        gen.build()
