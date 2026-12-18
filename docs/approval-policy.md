# When a field is approved without a person

One policy, `app/modules/eligibility.py`, is applied to both extraction paths. A field is `auto` only when all of these hold:

1. The value is not blank.
2. A second, independent reader gave the same value.
3. The value is on the page (`grounded`).
4. The value is printed under its own field's label (`field_associated`).
5. A suitable deterministic validator judged it: a check digit, a format rule, or for free text a passed cross-field check. The one exception
   is the free-text fields below.
6. No format, check-digit, confidence or cross-field check failed.
7. Nothing about where it sits is ambiguous.

## Risk levels

Every field has a risk level, a setting on the template field (`risk`, read by `eligibility.risk_level`; see
[document-types.md](document-types.md)). For the air waybill:

* **Critical**: AWB number, airports and routing codes, weights, pieces, every charge, declared values, currency, charges code. Always need
  a validator.
* **Free text**: shipper and consignee name and address, agent name, nature of goods, accounting information. May be approved without a
  validator, but only when conditions 1-4, 6 and 7 hold and every reader that read the field gave exactly the same value after normalisation
  (one reader reading something else holds it).
* **Standard**: everything else (carrier, agent IATA code, flight date, rate class, HS code, invoice reference, executed date and place).
  Need a validator; carrier has one when the airline code in a mod-7-valid AWB number confirms it.

## Validator types (`app/modules/validators.py`)

A template field may name a reusable validator type (`validator`), independent of the document type, so an invoice can use the same ones:
`iata_airport` (a code on the bundled OurAirports list, a bracketed listed code, or an exact listed airport or city name; partial names
fail), `date` (a real calendar date in the forms trade documents print), `amount_or_nvd` (NVD, NCV, NVC or an amount) and `hs_code`
(digits and dots, 6-10 digits). A failure is a rule finding, so the field goes to review. The air waybill also checks that the
destination code and the airport of destination name the same airport or city; disagreement flags both. The airport list is
`app/reference/iata_airports.csv` (public domain; source and date in its header).

Anything else is `spot_check`, or `review` when a rule fails or the readers disagree. Every missing condition is named in the field's
`reasons`. `grounded` (the value is somewhere on the page) and `field_associated` (it is this field's) are stored separately.

## Field association (`app/modules/field_grounding.py`)

* The words come from the PDF's text layer, or from one Tesseract pass over the upright, processed page. The same words are stored for the
  Review screen, so coordinates match the image a reviewer sees.
* Headings are found by their printed captions: each template field's `aliases` (for the air waybill the standard IATA wording plus common
  variants, from its document type), or its label when it has none.
* Each word is given to at most one heading: the one above it in the same column, or the one to its left on the same line. Two claims means
  neither gets it. Captions at the foot of the form own the words above them.
* When a template matched, the value must also lie inside that field's template box.
* A heading missing from those words is looked for again: when the value is on the page, the area around it is read by Tesseract at three
  times the resolution. Only heading words are taken from that read; value words are never added or changed.
* The AWB number (a check of the air waybill document type only), which many forms print with no heading, counts as associated only when it passes mod-7 and is printed alone (an airport
  code aside) on a line at the top left and on a line at the top right, with no heading claiming it.
* The decision, failure reason, heading box and value boxes are stored on the field (`association`).

## Consequences to know before a pilot

* **A page read by one reader has no `auto` fields**: page mode off, a template-only document such as an ID card, or one page engine down with
  no matching template.
* **Audited trust promotion (`trust.py`) no longer changes anything.** It applied to template-path reads, which have one reader.
* **Names, addresses and descriptions can be auto-approved on unanimous agreement** under their own heading (see Risk levels). Airports,
  places and fields with no format rule (declared values, HS code, dates and so on) are not.
* **A field whose label cannot be found is not auto**, even after the re-read; the AWB number has its own position rule. Tesseract loses
  small labels on poor scans.

## Effect measured on the dev set

Replay of saved dev-set engine replies (`scripts/eval_configs.py`: two page engines plus the template read, 8 documents, 264 fields). These
are development figures from labels not yet verified by a second person; they are not an accuracy claim.

| Policy | auto | wrong at auto |
|---|---|---|
| Before (grounded, rules, agreement) | 153 (58%) | 1 |
| Field association and validators required | 35 (13%) | 0 |
| + missed headings read again, AWB position rule | 44 (17%) | 0 |
| + free text on unanimous agreement (now) | 61 (23%) | 0 |

At the 35 stage, of the 118 fields approved before and held, 64 have a label that was not found (mostly on scans; 25 of them also lack a validator),
36 lack only a suitable validator, and 18 were not under their label or were ambiguous. Some of those 18 are correct values on layouts these rules do not model (for example a two-level
"Rate Class / Commodity Item No." heading). Coverage is the price of this change; better label reading on scans is the main way to win it back.

`scripts/evaluate_accuracy.py`, `evaluate_forms.py`, `evaluate_gold.py` and `evaluate_layer_registration.py` report Module 7's tier, before this
policy, so their `auto` counts are not what the application shows.
