"""scripts/gen_field_dictionary.py: every field has an invented example that passes its own rules, and the label-rules table parses."""

from __future__ import annotations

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

