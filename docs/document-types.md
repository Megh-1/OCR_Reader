# Document types

The pipeline reads a document type from configuration. The air waybill is the first one; an invoice or another document is a new base
template plus, if it needs them, its own named checks. Nothing about the air waybill is applied to another type.

## Where each setting lives

| Setting | Where | Used by |
|---|---|---|
| Base schema: which document type a template reads | `hints.base_schema` on the template (default `air_waybill`) | `page_pipeline.base_template`, `document_type_of` |
| The page reader's field list and wording | `reader` (`label`, `description`, optional `sharper`) on each field of the base template, in template order | `page_pipeline.reader_fields` -> `page_reader.build_prompt` |
| Printed headings | `aliases` on each template field (none: the field's label) | `field_grounding.PageLayout` |
| Risk level | `risk` on each template field: `critical`, `standard` or `free_text` | `eligibility.risk_level` / `blockers` |
| A format regex does not validate the field | `free_text` on each template field | `eligibility.has_suitable_validator` |
| How two readings of a field are compared | `compare_as` on each template field: `amount`, `date`, `code` or `text` (a validator type that names a comparison - date, amount_or_nvd, iata_airport - decides instead) | `page_tiers` (`compare.values_agree`, `validators.comparison_kind`), `page_reader.normalise_value` |
| The page reader's instructions, schema name, halves split | the document type (`app/schemas/document_types.py`) | `page_reader.reader_fields` |
| Checks that belong to one type | named in `DocumentType.checks` | see below |
| Check digit, validator types, cross-field checks | the template field (`checksum`, `validator`) and the template (`checks`), as before | `validation.py`, `checks.py` |

Template fields are stored as JSON, so these settings needed no migration. A field saved without a setting gets it from its document type's
table for that field id (`complete_fields`, run when a template is saved and when it is loaded), else the plain default: aliases = its
label, risk `standard`, not free text, not in the page reader's prompt, compared as text. That is how templates stored before this change read exactly as
they did. A setting saved with the field is never replaced. The template designer keeps all of them on save, and lets you edit the risk,
the comparison, the free-text flag and the printed headings of a field.

A document type with no entry in `app/schemas/document_types.py` gets generic settings: reader instructions from its name ("You read one
invoice page ..."), no halves split, no named checks, no caption layout. So a new type needs only its templates: a base template whose
fields carry `reader` settings (and `aliases`, `risk`, `free_text`), and templates that name it in `hints.base_schema`.

## The air waybill's own checks (named in its document type)

* `awb_number_at_top`: the AWB number may be associated where the IATA form prints it without a heading (top left and top right, mod-7).
* `awb_number_compact`: the page reader's normalisation of a read AWB number (`205-8434 0115` -> `205-84340115`).
* `iata_captions`: the IATA caption layout in field association - the other captions that end a neighbour's cell (for example "Tax"),
  the footer captions, the two-line "Rate / Charge", the short "To" and "Total" headings found next to their anchors, and the wide cells.

The mod-7 check digit (`checksum: iata_awb_mod7` on `awb_number`) and the destination check (`same_airport` between `destination_code`
and `airport_of_destination`) were already declared on the air waybill templates, not applied globally; they are unchanged.

## Comparing two readings (`compare_as`)

* `amount`: as a number after removing thousands commas, trailing decimal zeros and a weight unit (1,250.00 = 1250 = 1250.0 KG); the
  page reader's "normalise" variant also repairs the number format of these fields (a unit word in front, "." as a thousands separator).
* `date`: as a calendar date (14 MAR 2025 = 14/03/2025 = 2025-03-14; a numeric date whose day and month could be swapped only by its digits).
* `code`: upper case with every space and punctuation mark dropped (EK 0999 = ek-0999); every letter and digit must match.
* `text`: case, runs of spaces and punctuation dropped; nothing else is forgiven.

The air waybill compares its nine goods-row and charges-summary amounts (pieces, gross and chargeable weight, rate, total, weight charge
prepaid, the two other-charges totals, total prepaid) as amounts, exactly the fields the former `NUMERIC_FIELDS` listed; its declared values,
dates and airports keep the comparison their validator type names. `compare.values_agree` without a `compare_as` (the scorer,
`scripts/score_real.py`) uses the default document type's setting for the field id, so scores are computed exactly as before.

Still keyed by air waybill field id: `compare._LEADING_LABEL` (an "HS CODE" / "INV" label in front of `hs_code` / `invoice_reference` is
ignored when comparing).

## Proof that the air waybill did not change

* The page reader's prompts are byte-identical to before for all 55 combinations of variant, part, embedded text and field subset (the
  test pins the sha256 of the full prompt and the skeleton prompt).
* The air waybill seed templates carry exactly the former risk sets, free-text set and aliases (`tests/test_document_types.py`).
* Dev replay (8 documents; page engines' saved reads plus the in-process template reader): every output file byte-identical to main
  (per field value, tier and reasons), for this change and again for `compare_as`: with all switches off and with `TEMPLATE_ASSIGN=grow`, `TEMPLATE_COMBINE=1`,
  `TEMPLATE_BOX_ASSOCIATION=1`; also identical when the new code reads the templates main had stored (no new settings in them).

`tests/test_document_types.py` reads a made-up 5-field invoice through the same pipeline with its own fields, aliases and risk levels, and compares its amount
as an amount (1,250.00 = 1250) and its text as text (UNIT 1,250 TRADING is not UNIT 1250 TRADING).
