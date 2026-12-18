# Template switches A vs B on DEV (aggregate numbers only)

Run on 2026-12-17 on Kaggle (GPU T4 x2, private notebook `phase-c-template-ab`), main at 4da1f2f (includes PR #9). Full application,
the 8 DEV documents (4 digital, 4 scan), raw input, verified labels, half-page reads off in both configurations, one repeat each, a fresh
database with templates seeded by `scripts/seed_templates.py`. Models, prompts, thresholds and the scorer are unchanged; the held-out set
was not touched. Per-document outputs are kept private and encrypted, outside the repository.

* **A**: every new switch off (today's default): `TEMPLATE_ASSIGN=crop`, `TEMPLATE_COMBINE=0`, `TEMPLATE_BOX_ASSOCIATION=0`, `TEMPLATE_HINT_FALLBACK=0`.
* **B**: `TEMPLATE_ASSIGN=grow_digital`, `TEMPLATE_COMBINE=1`, `TEMPLATE_BOX_ASSOCIATION=1`, `TEMPLATE_HINT_FALLBACK=1`.

## Result

| config | input | fields | right | % right | auto | % auto | wrong@auto | not on page | median s/doc | s/page |
|---|---|---|---|---|---|---|---|---|---|---|
| A | digital | 132 | 119 | 90.2 | 53 | 40.2 | 0 | 1 | 124 | 124 |
| A | scan | 132 | 106 | 80.3 | 20 | 15.2 | 0 | 46 | 967 | 125 |
| A | all | 264 | 225 | 85.2 | 73 | 27.7 | 0 | 47 | 155 | 125 |
| B | digital | 132 | 123 | 93.2 | 69 | 52.3 | 0 | 1 | 125 | 124 |
| B | scan | 132 | 106 | 80.3 | 20 | 15.2 | 0 | 46 | 968 | 125 |
| B | all | 264 | 229 | 86.7 | 89 | 33.7 | 0 | 47 | 154 | 125 |

"Not on page" is a value with no fuzzy match in the page's text layer or Tesseract OCR; on scans it counts OCR misses too, so it is an
upper bound there. No engine failed on page 1 and every document completed in both configurations. Scans take longer per document
because they have more pages; time per page is the same.

A reproduces the no-halves figures of `docs/halves-benchmark.md` (225 right, 73 auto). B changes only digital documents, as
`grow_digital` implies: +4 right and +16 auto-approved, still 0 wrong at auto, at no measurable time cost. Scans are identical.

## Per field (right/auto/wrong@auto, out of 4 documents per input)

| field | A digital | A scan | B digital | B scan |
|---|---|---|---|---|
| accounting_information | 3/2/0 | 3/1/0 | 3/2/0 | 3/1/0 |
| agent_iata_code | 4/4/0 | 1/0/0 | 4/4/0 | 1/0/0 |
| agent_name | 2/2/0 | 4/2/0 | 4/2/0 | 4/2/0 |
| airport_of_departure | 4/2/0 | 1/0/0 | 4/2/0 | 1/0/0 |
| airport_of_destination | 4/0/0 | 4/0/0 | 4/1/0 | 4/0/0 |
| awb_number | 4/0/0 | 4/0/0 | 4/1/0 | 4/0/0 |
| carrier | 4/0/0 | 4/0/0 | 4/1/0 | 4/0/0 |
| chargeable_weight | 4/2/0 | 4/3/0 | 4/3/0 | 4/3/0 |
| charges_code | 4/3/0 | 1/0/0 | 4/3/0 | 1/0/0 |
| consignee_address | 4/0/0 | 3/0/0 | 4/0/0 | 3/0/0 |
| consignee_name | 4/4/0 | 4/0/0 | 4/4/0 | 4/0/0 |
| currency | 4/3/0 | 3/0/0 | 4/3/0 | 3/0/0 |
| declared_value_carriage | 3/2/0 | 3/0/0 | 3/3/0 | 3/0/0 |
| declared_value_customs | 3/2/0 | 4/0/0 | 3/3/0 | 4/0/0 |
| destination_code | 2/0/0 | 2/0/0 | 4/1/0 | 2/0/0 |
| executed_date | 4/2/0 | 4/0/0 | 4/2/0 | 4/0/0 |
| executed_place | 4/0/0 | 4/0/0 | 4/0/0 | 4/0/0 |
| first_carrier_code | 4/3/0 | 3/0/0 | 4/3/0 | 3/0/0 |
| flight_date | 3/2/0 | 3/0/0 | 3/3/0 | 3/0/0 |
| gross_weight | 4/2/0 | 4/2/0 | 4/2/0 | 4/2/0 |
| hs_code | 3/2/0 | 3/2/0 | 3/2/0 | 3/2/0 |
| invoice_reference | 3/0/0 | 3/0/0 | 3/0/0 | 3/0/0 |
| nature_of_goods | 3/3/0 | 1/0/0 | 3/3/0 | 1/0/0 |
| pieces_rcp | 4/3/0 | 4/3/0 | 4/3/0 | 4/3/0 |
| prepaid_weight_charge | 4/0/0 | 4/1/0 | 3/1/0 | 4/1/0 |
| rate_charge | 4/2/0 | 4/2/0 | 4/3/0 | 4/2/0 |
| rate_class | 3/1/0 | 3/0/0 | 4/1/0 | 3/0/0 |
| shipper_address | 4/0/0 | 2/0/0 | 4/1/0 | 2/0/0 |
| shipper_name | 3/2/0 | 4/0/0 | 3/2/0 | 4/0/0 |
| total_charge | 4/2/0 | 4/2/0 | 4/3/0 | 4/2/0 |
| total_other_charges_agent | 4/0/0 | 3/2/0 | 4/2/0 | 3/2/0 |
| total_other_charges_carrier | 4/0/0 | 4/0/0 | 4/2/0 | 4/0/0 |
| total_prepaid | 4/3/0 | 4/0/0 | 4/3/0 | 4/0/0 |

One field got worse under B: `prepaid_weight_charge` on digital, 4 right to 3. The new wrong value went to review, not auto.

## Limits

One repeat of 4 digital and 4 scan documents. A ±2-field difference is within what this can resolve; +16 auto-approved with 0 wrong
at auto on digital is not. Whether B becomes the default is a decision for the reviewers; this run does not change any default.

**Decision (2026-12-18):** B is the default from this date (app/config.py, `.env.example`, `deploy/`). A remains available by setting
`TEMPLATE_ASSIGN=crop` and `TEMPLATE_COMBINE`, `TEMPLATE_BOX_ASSOCIATION`, `TEMPLATE_HINT_FALLBACK` to `0`. Replays and benchmarks name the configuration they measure with
`--template-config A|B|env` (scripts/template_switches.py; default A), so a measurement never depends on the app's defaults.
