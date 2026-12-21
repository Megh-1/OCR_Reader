# Label rules

Configuration C retains the B_ACN goods contract. Read the description separately from the tariff code and invoice reference.
Read a single HS code. Do not silently reduce an unexpected list to one code. Keep ACN seeded alongside the original templates
when comparing B_ACN and C.

The first two rows below describe a separate experimental output contract. To measure it, enable both
`LABEL_RULES=1` and `EXPAND_GOODS_CELL=1` with explicit environment settings. Use separately adjudicated labels
before making accuracy claims for that contract. Preserve the original labels and scorer.

| Field | Rule | Example (made up) |
|---|---|---|
| `nature_of_goods` | All the text printed in the goods column below its heading, every line in order, joined by one space: description, tariff codes, invoice and job references, dimensions | `WIDGETS HS CODE 1234.56 DIMS 10x20x30/1` |
| `hs_code` | Every tariff code, in printed order, each code once, separated by a comma and a space. The code only, without "HS CODE" | `1234.56, 7890.12` |
| `flight_date` | The first leg only: the first flight with its date, as printed | `XY848/30`, not `XY848/30 XY112/31` |
| `first_carrier_code` | The airline's 2-character code, also when the form prints the airline's name or a flight number | `XY` |
| every field | Keep the printed characters, punctuation included. Runs of spaces and line breaks become one space. Straight and curly quotes are the same; write straight ones | `"FREIGHT PREPAID"` |

Notes:

* `carrier` (the airline that issued the waybill) stays the printed **name**; the 2-character rule is for `first_carrier_code`.
* `hs_code` and `invoice_reference` keep their own fields, although expanded output also repeats their text in `nature_of_goods`.
* A code printed twice is written once.

**Open question.** Some forms print the first leg's flight in the "By first carrier" cell and the later legs under "Flight/Date". The app
takes the first flight of the "Flight/Date" cell. If the first leg of the journey is meant, that case needs another rule; the label of one
DEV document depends on it.

## In the app

`LABEL_RULES=1` enables the flight, carrier and typography rules. A, B and C explicitly disable cell expansion.
The document type defines which output rules require expansion. Prompts, template reads, validation and tiering
all use the same active rules. A reader can only contribute values it read.

With label rules enabled and expansion off, multiple distinct marked codes on the page require a human
choice even when both readers give one code. Repeated mentions of the same code do not count twice.
A description that still contains a marked tariff code, repeated number labels or a dated number reference also needs review.
The reviewer sees the original proposal and decides where the multiline description ends.
These checks can only use
markers visible in the available text layer or OCR.

In expanded mode the template returns the full goods cell. Check and ground each code individually.
A list completed from goods text cannot be automatic (`completed_by_label_rule`). Even unanimous direct
readings of either expanded field require a person (`expanded_cell_requires_review` when otherwise eligible).
Disagreement and validation failures keep their stricter review outcomes.
