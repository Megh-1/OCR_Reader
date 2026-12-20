# Label rules

What a field holds when the form prints more than one thing that could be meant. Decided by the project owner on 2026-12-20. They apply
to the **labels** (what a person writes down when reading the page) and to the **output** (what the app returns), so the two can be
compared.

| Field | Rule | Example (made up) |
|---|---|---|
| `nature_of_goods` | All the text printed in the goods column below its heading, every line in order, joined by one space: description, tariff codes, invoice and job references, dimensions | `WIDGETS HS CODE 1234.56 DIMS 10x20x30/1` |
| `hs_code` | Every tariff code, in printed order, each code once, separated by a comma and a space. The code only, without "HS CODE" | `1234.56, 7890.12` |
| `flight_date` | The first leg only: the first flight with its date, as printed | `XY848/30`, not `XY848/30 XY112/31` |
| `first_carrier_code` | The airline's 2-character code, also when the form prints the airline's name or a flight number | `XY` |
| every field | Keep the printed characters, punctuation included. Runs of spaces and line breaks become one space. Straight and curly quotes are the same; write straight ones | `"FREIGHT PREPAID"` |

Notes:

* `carrier` (the airline that issued the waybill) stays the printed **name**; the 2-character rule is for `first_carrier_code`.
* `hs_code` and `invoice_reference` keep their own fields, although their text is now also part of `nature_of_goods`.
* A code printed twice is written once.

**Open question.** Some forms print the first leg's flight in the "By first carrier" cell and the later legs under "Flight/Date". The app
takes the first flight of the "Flight/Date" cell. If the first leg of the journey is meant, that case needs another rule; the label of one
DEV document depends on it.

## In the app

`LABEL_RULES=1` (app/config.py; off by default) makes the output follow the table:

* Every reader's values go through `app/modules/label_rules.py` before they are compared. The rules only select, order or join what a
  reader copied off the page. An airline name that is not in the module's list stays as it was read.
* A tariff-code list that a rule completed from the goods text is never `auto` (`completed_by_label_rule`): no reader gave that list for the
  field. Once the page engines are asked for every code, their own lists can agree and be approved as usual.
* Each code of a list is checked against the field's rules, and looked for on the page, on its own.
* The template reader returns the whole goods cell. On text-layer pages these are the printed characters.
* The page engines are asked for these fields in the rules' words (`DocumentType.output_rules`, app/schemas/document_types.py). The other
  fields' wording does not change.

Which rule belongs to which field is a setting of the document type, so an invoice can have its own.
