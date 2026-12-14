# When a field is approved without a person

One policy, `app/modules/eligibility.py`, is applied to both extraction paths. A field is `auto` only when all of these hold:

1. The value is not blank.
2. A second, independent reader gave the same value.
3. The value is on the page (`grounded`).
4. The value is printed under its own field's label (`field_associated`).
5. A suitable deterministic validator judged it: a check digit, a format rule, or for free text a passed cross-field check.
6. No format, check-digit, confidence or cross-field check failed.
7. Nothing about where it sits is ambiguous.

Anything else is `spot_check`, or `review` when a rule fails or the readers disagree. Every missing condition is named in the field's
`reasons`. `grounded` (the value is somewhere on the page) and `field_associated` (it is this field's) are stored separately.

## Field association (`app/modules/field_grounding.py`)

* The words come from the PDF's text layer, or from one Tesseract pass over the upright, processed page. The same words are stored for the
  Review screen, so coordinates match the image a reviewer sees.
* Headings are found by their printed captions (standard IATA wording plus common variants, `LABEL_ALIASES`).
* Each word is given to at most one heading: the one above it in the same column, or the one to its left on the same line. Two claims means
  neither gets it. Captions at the foot of the form own the words above them.
* When a template matched, the value must also lie inside that field's template box.
* The decision, failure reason, heading box and value boxes are stored on the field (`association`).

## Consequences to know before a pilot

* **A page read by one reader has no `auto` fields**: page mode off, a template-only document such as an ID card, or one page engine down with
  no matching template.
* **Audited trust promotion (`trust.py`) no longer changes anything.** It applied to template-path reads, which have one reader.
* **Free text is not auto-approved**: names, addresses, airports, goods descriptions, places. Carrier can be, when the airline code in a
  mod-7-valid AWB number confirms it. Fields with no format rule (declared values, HS code, dates and so on) are not auto either.
* **A field whose label cannot be found is not auto.** Some forms print no label for a field (often the AWB number at the top), and
  Tesseract loses small labels on poor scans.

## Effect measured on the dev set

Replay of saved dev-set engine replies (`scripts/eval_configs.py`: two page engines plus the template read, 8 documents, 264 fields). These
are development figures from labels not yet verified by a second person; they are not an accuracy claim.

| Policy | auto | wrong at auto |
|---|---|---|
| Before (grounded, rules, agreement) | 153 (58%) | 1 |
| Now | 35 (13%) | 0 |

Of the 118 fields approved before and held now, 64 have a label that was not found (mostly on scans; 25 of them also lack a validator),
36 lack only a suitable validator, and 18 were not under their label or were ambiguous. Some of those 18 are correct values on layouts these rules do not model (for example a two-level
"Rate Class / Commodity Item No." heading). Coverage is the price of this change; better label reading on scans is the main way to win it back.

`scripts/evaluate_accuracy.py`, `evaluate_forms.py`, `evaluate_gold.py` and `evaluate_layer_registration.py` report Module 7's tier, before this
policy, so their `auto` counts are not what the application shows.
