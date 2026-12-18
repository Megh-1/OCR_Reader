# Template-guided extraction: page scan + template scan

Branch `feat/template-guided-extraction`. The plan, stage by stage: a page word layer (Stage 1), box assignment with overflow
(`app/modules/box_assign.py`, Stage 2), the template reader using it (Stage 3), the page engines and the template reader combined (Stage 4),
approval (Stage 5), batches with a chosen template (Stage 6), the template designer (Stage 7) and the Review screen (Stage 8). Every new
behaviour sits behind a config switch whose default is today's behaviour.

Data rules: synthetic documents (`data/demo_50`) and the 8 real dev documents (`data/eval_real/dev`, labels not yet verified by a second
person). The held-out test set is not used. Only counts are reported here, never document values.

## Stage 0: baseline (main at 63aaac3, no code changes)

How it was measured: the API and three workers on a scratch schema of the test database, `READER_MODE=template`, documents submitted as one
batch with no type hint (`scripts/export_batch_json.py` for demo_50, `scripts/run_eval_real.py` for dev), causes by `scripts/loop_taxonomy.py`.
The dev replay is `scripts/eval_configs.py` over the saved real Qwen3-VL and GLM-OCR reads.

**Not measured: `page_first` on demo_50.** There are no saved Qwen3-VL / GLM-OCR reads for demo_50 and no GPU here; without its page engines
`page_first` falls back to the template reader capped at spot check, so it adds nothing to the table below. Stages 4 and 5 are measured on the
dev replay now, and on demo_50 once saved page-engine reads exist for it.

### Template reader alone (crop), demo_50: 50 synthetic documents, 33 fields each

| kind | fields | right | auto | wrong at auto | spot_check | review |
|---|---|---|---|---|---|---|
| digital | 792 | 608 | 0 | 0 | 653 | 139 |
| photo | 264 | 16 | 0 | 0 | 29 | 169 |
| scan | 594 | 92 | 0 | 0 | 140 | 421 |
| all | 1650 | 716 | 0 | 0 | 822 | 729 |

3 documents are refused at identification (all scans; their fields count as wrong). A page read by one reader is never `auto` (approval
policy), so auto is 0 by design for the template reader on its own.

Per field (all kinds):

| field | right | auto | wrong at auto |
|---|---|---|---|
| accounting_information | 16/50 | 0 | 0 |
| agent_iata_code | 14/50 | 0 | 0 |
| agent_name | 20/50 | 0 | 0 |
| airport_of_departure | 20/50 | 0 | 0 |
| airport_of_destination | 18/50 | 0 | 0 |
| awb_number | 31/50 | 0 | 0 |
| carrier | 33/50 | 0 | 0 |
| chargeable_weight | 26/50 | 0 | 0 |
| charges_code | 25/50 | 0 | 0 |
| consignee_address | 5/50 | 0 | 0 |
| consignee_name | 8/50 | 0 | 0 |
| currency | 21/50 | 0 | 0 |
| declared_value_carriage | 22/50 | 0 | 0 |
| declared_value_customs | 21/50 | 0 | 0 |
| destination_code | 25/50 | 0 | 0 |
| executed_date | 23/50 | 0 | 0 |
| executed_place | 25/50 | 0 | 0 |
| first_carrier_code | 24/50 | 0 | 0 |
| flight_date | 23/50 | 0 | 0 |
| gross_weight | 23/50 | 0 | 0 |
| hs_code | 34/50 | 0 | 0 |
| invoice_reference | 31/50 | 0 | 0 |
| nature_of_goods | 32/50 | 0 | 0 |
| pieces_rcp | 24/50 | 0 | 0 |
| prepaid_weight_charge | 23/50 | 0 | 0 |
| rate_charge | 26/50 | 0 | 0 |
| rate_class | 23/50 | 0 | 0 |
| shipper_address | 7/50 | 0 | 0 |
| shipper_name | 10/50 | 0 | 0 |
| total_charge | 25/50 | 0 | 0 |
| total_other_charges_agent | 20/50 | 0 | 0 |
| total_other_charges_carrier | 21/50 | 0 | 0 |
| total_prepaid | 17/50 | 0 | 0 |

### Causes, demo_50, template reader alone (`scripts/loop_taxonomy.py`)

| cause | digital | scan | photo | all |
|---|---|---|---|---|
| ID | 0 | 33 | 66 | 99 |
| PRE | 0 | 59 | 118 | 177 |
| VAL | 103 | 21 | 3 | 127 |
| GATE | 505 | 71 | 13 | 589 |
| FMT | 2 | 17 | 0 | 19 |
| ML | 16 | 5 | 0 | 21 |
| LOC | 117 | 184 | 34 | 335 |
| REC | 49 | 86 | 7 | 142 |
| UNK | 0 | 118 | 23 | 141 |

1,650 fields. The 47 identified documents re-read in-process gave the same values as the API (`values_match_api` 33 of 33 on each).
GATE dominates because a single reader is never auto: these are right values held only by that rule. LOC (the value is not in the box it
was read from) is 335 here; `docs/tesseract-baseline.md` reported 639 on an older version of the pipeline.

### Which dev documents match which template

All 8 dev documents are identified, none refused: 01, 02, 06, 08, 11, 12 as `air_waybill_bkk`; 09, 10 as `air_waybill`.

### Template reader alone (crop), dev: 8 real documents

| kind | docs | fields | right | auto | wrong at auto |
|---|---|---|---|---|---|
| digital | 4 | 132 | 110 | 0 | 0 |
| scan | 4 | 132 | 28 | 0 | 0 |
| all | 8 | 264 | 138 | 0 | 0 |

No photographs in the dev split.

| field | digital right | digital auto / wrong | scan right | scan auto / wrong |
|---|---|---|---|---|
| awb_number | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| carrier | 3/4 | 0 / 0 | 2/4 | 0 / 0 |
| shipper_name | 4/4 | 0 / 0 | 0/4 | 0 / 0 |
| shipper_address | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| consignee_name | 4/4 | 0 / 0 | 1/4 | 0 / 0 |
| consignee_address | 4/4 | 0 / 0 | 0/4 | 0 / 0 |
| agent_name | 4/4 | 0 / 0 | 2/4 | 0 / 0 |
| agent_iata_code | 4/4 | 0 / 0 | 0/4 | 0 / 0 |
| airport_of_departure | 4/4 | 0 / 0 | 0/4 | 0 / 0 |
| airport_of_destination | 4/4 | 0 / 0 | 2/4 | 0 / 0 |
| destination_code | 4/4 | 0 / 0 | 1/4 | 0 / 0 |
| first_carrier_code | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| flight_date | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| currency | 4/4 | 0 / 0 | 0/4 | 0 / 0 |
| charges_code | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| declared_value_carriage | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| declared_value_customs | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| accounting_information | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| pieces_rcp | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| gross_weight | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| rate_class | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| chargeable_weight | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| rate_charge | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| total_charge | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| nature_of_goods | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| hs_code | 3/4 | 0 / 0 | 4/4 | 0 / 0 |
| invoice_reference | 3/4 | 0 / 0 | 4/4 | 0 / 0 |
| prepaid_weight_charge | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| total_other_charges_agent | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| total_other_charges_carrier | 3/4 | 0 / 0 | 0/4 | 0 / 0 |
| total_prepaid | 3/4 | 0 / 0 | 1/4 | 0 / 0 |
| executed_date | 4/4 | 0 / 0 | 0/4 | 0 / 0 |
| executed_place | 4/4 | 0 / 0 | 3/4 | 0 / 0 |
| **all** | 110/132 | 0 / 0 | 28/132 | 0 / 0 |

### Full pipeline, dev replay (Qwen3-VL + GLM-OCR + template reader)

| kind | fields | right | auto | wrong at auto |
|---|---|---|---|---|
| digital | 132 | 119 | 67 | 0 |
| scan | 132 | 109 | 18 | 0 |
| all | 264 | 228 | **85** | **0** |

With the template reads made by today's code (above) instead of the saved ones, the replay is the same: 85 auto, 0 wrong (Qwen3-VL +
template reader alone: 70 auto, 0 wrong). Later stages compare against these.

| field | digital right | digital auto / wrong | scan right | scan auto / wrong |
|---|---|---|---|---|
| awb_number | 4/4 | 0 / 0 | 4/4 | 1 / 0 |
| carrier | 4/4 | 0 / 0 | 4/4 | 0 / 0 |
| shipper_name | 4/4 | 3 / 0 | 4/4 | 0 / 0 |
| shipper_address | 4/4 | 1 / 0 | 2/4 | 0 / 0 |
| consignee_name | 4/4 | 4 / 0 | 4/4 | 1 / 0 |
| consignee_address | 3/4 | 1 / 0 | 3/4 | 0 / 0 |
| agent_name | 2/4 | 2 / 0 | 4/4 | 2 / 0 |
| agent_iata_code | 4/4 | 4 / 0 | 3/4 | 0 / 0 |
| airport_of_departure | 2/4 | 2 / 0 | 3/4 | 0 / 0 |
| airport_of_destination | 4/4 | 1 / 0 | 4/4 | 0 / 0 |
| destination_code | 1/4 | 0 / 0 | 2/4 | 0 / 0 |
| first_carrier_code | 4/4 | 3 / 0 | 3/4 | 0 / 0 |
| flight_date | 4/4 | 2 / 0 | 3/4 | 1 / 0 |
| currency | 4/4 | 3 / 0 | 4/4 | 0 / 0 |
| charges_code | 4/4 | 3 / 0 | 1/4 | 0 / 0 |
| declared_value_carriage | 4/4 | 2 / 0 | 4/4 | 0 / 0 |
| declared_value_customs | 4/4 | 3 / 0 | 4/4 | 0 / 0 |
| accounting_information | 4/4 | 3 / 0 | 3/4 | 1 / 0 |
| pieces_rcp | 4/4 | 4 / 0 | 4/4 | 0 / 0 |
| gross_weight | 4/4 | 3 / 0 | 4/4 | 2 / 0 |
| rate_class | 2/4 | 0 / 0 | 2/4 | 0 / 0 |
| chargeable_weight | 4/4 | 3 / 0 | 4/4 | 3 / 0 |
| rate_charge | 4/4 | 3 / 0 | 4/4 | 2 / 0 |
| total_charge | 4/4 | 3 / 0 | 4/4 | 1 / 0 |
| nature_of_goods | 3/4 | 3 / 0 | 1/4 | 0 / 0 |
| hs_code | 3/4 | 2 / 0 | 1/4 | 1 / 0 |
| invoice_reference | 3/4 | 0 / 0 | 3/4 | 0 / 0 |
| prepaid_weight_charge | 4/4 | 1 / 0 | 4/4 | 0 / 0 |
| total_other_charges_agent | 4/4 | 1 / 0 | 3/4 | 1 / 0 |
| total_other_charges_carrier | 4/4 | 1 / 0 | 4/4 | 1 / 0 |
| total_prepaid | 4/4 | 4 / 0 | 4/4 | 1 / 0 |
| executed_date | 4/4 | 2 / 0 | 4/4 | 0 / 0 |
| executed_place | 4/4 | 0 / 0 | 4/4 | 0 / 0 |
| **all** | 119/132 | 67 / 0 | 109/132 | 18 / 0 |

## Stage 3: the template reader with grow (`TEMPLATE_ASSIGN`)

`TEMPLATE_ASSIGN=grow` reads every field from the page word layer through `box_assign` (Stage 2); a field whose cell holds no page word is
re-read at 3x on the OCR rendering, and failing that read as before. Measured with the template reader alone, as in Stage 0.

| template reader alone | crop | grow |
|---|---|---|
| demo_50 digital, right of 792 | 608 | **620** |
| demo_50 scan, right of 594 | 92 | 89 |
| demo_50 photo, right of 264 | 16 | 8 |
| demo_50 all, right of 1650 | 716 | 717 |
| demo_50 LOC (loop_taxonomy) | 335 | 323 |
| dev digital, right of 132 | 110 | **111** |
| dev scan, right of 132 | 28 | 24 |
| dev values not on the page ("hallucinations") | 61 | 73 |

Wrong at auto is 0 in every column: a page read by one reader is never auto. demo_50 refused 3 documents either way.

Causes with grow, demo_50 (compare Stage 0):

| cause | digital | scan | photo | all |
|---|---|---|---|---|
| ID | 0 | 33 | 66 | 99 |
| PRE | 0 | 64 | 125 | 189 |
| VAL | 111 | 21 | 4 | 136 |
| GATE | 509 | 68 | 4 | 581 |
| FMT | 7 | 20 | 0 | 27 |
| ML | 20 | 9 | 3 | 32 |
| LOC | 109 | 181 | 33 | 323 |
| REC | 36 | 81 | 6 | 123 |
| UNK | 0 | 117 | 23 | 140 |

What it shows:

* **Text-layer pages gain.** Values cut off at their box are read whole (a shipper address, dates missing their first letters, an AWB
  number the box clipped).
* **Scans and photos lose.** The page's one Tesseract read (`--psm 6`, whole page) is a worse reading of a value than the template's own
  per-box read, which tries several segmentation modes on each crop; growth also picks up neighbouring debris. LOC falls by 12, not "clearly".
* A first grow run lost more on scans (dev scan 20 of 132): growth took ruling debris (`|`, `_`), low-confidence garbage, a value word that
  looked like a caption, and multiline growth spread sideways into the next cell. Three fixes followed before the numbers above: an OCR page
  layer skips words with no letter or digit and words under confidence 40; a caption is stripped from a box only when the whole caption lies
  in it; a multiline field's lower lines take only the run under its column.
* Hence a third value, `TEMPLATE_ASSIGN=grow_digital`: grow on text-layer pages, crop on scans and photos. On these runs it would read
  demo_50 at 620 + 92 + 16 = 728 right, dev at 111 + 28 = 139.

demo_50, per field, right of 50 (template reader alone):

| field | crop | grow |
|---|---|---|
| accounting_information | 16 | 14 |
| agent_iata_code | 14 | 14 |
| agent_name | 20 | 22 |
| airport_of_departure | 20 | 19 |
| airport_of_destination | 18 | 25 |
| awb_number | 31 | 31 |
| carrier | 33 | 31 |
| chargeable_weight | 26 | 26 |
| charges_code | 25 | 22 |
| consignee_address | 5 | 7 |
| consignee_name | 8 | 9 |
| currency | 21 | 25 |
| declared_value_carriage | 22 | 23 |
| declared_value_customs | 21 | 25 |
| destination_code | 25 | 24 |
| executed_date | 23 | 23 |
| executed_place | 25 | 23 |
| first_carrier_code | 24 | 23 |
| flight_date | 23 | 23 |
| gross_weight | 23 | 16 |
| hs_code | 34 | 29 |
| invoice_reference | 31 | 32 |
| nature_of_goods | 32 | 30 |
| pieces_rcp | 24 | 20 |
| prepaid_weight_charge | 23 | 26 |
| rate_charge | 26 | 25 |
| rate_class | 23 | 23 |
| shipper_address | 7 | 10 |
| shipper_name | 10 | 12 |
| total_charge | 25 | 26 |
| total_other_charges_agent | 20 | 19 |
| total_other_charges_carrier | 21 | 21 |
| total_prepaid | 17 | 19 |

dev, per field, right (digital of 4 / scan of 4):

| field | crop digital | grow digital | crop scan | grow scan |
|---|---|---|---|---|
| awb_number | 3 | 3 | 1 | 2 |
| carrier | 3 | 3 | 2 | 2 |
| shipper_name | 4 | 4 | 0 | 0 |
| shipper_address | 3 | 4 | 0 | 0 |
| consignee_name | 4 | 4 | 1 | 0 |
| consignee_address | 4 | 4 | 0 | 0 |
| agent_name | 4 | 4 | 2 | 3 |
| agent_iata_code | 4 | 4 | 0 | 0 |
| airport_of_departure | 4 | 4 | 0 | 0 |
| airport_of_destination | 4 | 4 | 2 | 1 |
| destination_code | 4 | 4 | 1 | 0 |
| first_carrier_code | 3 | 3 | 0 | 0 |
| flight_date | 3 | 3 | 1 | 1 |
| currency | 4 | 4 | 0 | 0 |
| charges_code | 3 | 3 | 1 | 1 |
| declared_value_carriage | 3 | 3 | 0 | 0 |
| declared_value_customs | 3 | 3 | 1 | 0 |
| accounting_information | 3 | 3 | 0 | 0 |
| pieces_rcp | 3 | 3 | 0 | 0 |
| gross_weight | 3 | 3 | 0 | 0 |
| rate_class | 3 | 3 | 0 | 0 |
| chargeable_weight | 3 | 3 | 1 | 1 |
| rate_charge | 3 | 3 | 0 | 0 |
| total_charge | 3 | 3 | 0 | 0 |
| nature_of_goods | 3 | 3 | 1 | 0 |
| hs_code | 3 | 3 | 4 | 1 |
| invoice_reference | 3 | 3 | 4 | 4 |
| prepaid_weight_charge | 3 | 3 | 1 | 0 |
| total_other_charges_agent | 3 | 3 | 1 | 1 |
| total_other_charges_carrier | 3 | 3 | 0 | 0 |
| total_prepaid | 3 | 3 | 1 | 2 |
| executed_date | 4 | 4 | 0 | 2 |
| executed_place | 4 | 4 | 3 | 3 |

## Stage 4: page scan + template scan (`TEMPLATE_COMBINE`)

On a page a template matched, in page_first mode, the template reader's page scan (`box_assign.TemplateScan`, built by
`field_extraction.template_scan` from the same cached words) is passed to the tier step with the page engines' values. With
`TEMPLATE_COMBINE`:

* each engine value is compared with the text the template scan assigned to the field, after the type-aware normalisation used for reader
  agreement; the field is "in the box" when they are equal and the field is not contested;
* when the engine read more than the box holds, the box's region is extended over the words that directly continue it (the rest of its
  line, then the next lines of its column block, or the words before it on its line), word by word, while the text stays a prefix of the
  engine's value, never past another field's word or a caption; equal at the end, the extended text becomes the template reader's value;
* on a text-layer page, when the box's printed text disagrees with the engines, the printed text is kept as the value and the field goes to
  review (`template_text_disagrees`) - but only when that text passes the field's own format rules and validator and its box is not
  contested. Without that condition a page whose boxes sit on the printed captions (dev document 10) overruled correct engine values with
  "Gross", "Total" or "No. of Pieces" (8 values lost from auto); with it, it does not.

Dev replay (Qwen3-VL + GLM-OCR + the template reader, run in-process: `scripts/eval_configs.py --template-scan`; with crop and both switches
off it reproduces the Stage 0 baseline exactly):

| dev replay | right | auto | wrong at auto |
|---|---|---|---|
| Stage 0 baseline (crop) | 228 | 85 | 0 |
| grow, switches off | 228 | 86 | 0 |
| grow + TEMPLATE_COMBINE | **234** | 86 | 0 |

Gate: wrong at auto stays 0. The 6 more right values are digital fields where the engines misread and the text layer's characters are now
the value (they go to review, so auto does not change).

Crop -> grow (switches off), per field where something changed:

| field | digital auto / wrong, crop | grow | scan auto / wrong, crop | grow |
|---|---|---|---|---|
| shipper_address | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| consignee_name | 4 / 0 | 4 / 0 | 1 / 0 | 0 / 0 |
| agent_name | 2 / 0 | 2 / 0 | 2 / 0 | 3 / 0 |
| **all** | 67 / 0 | 68 / 0 | 18 / 0 | 18 / 0 |

right: crop digital 119, scan 109; grow digital 119, scan 109

grow -> grow + TEMPLATE_COMBINE:

| field | digital auto / wrong, grow | grow_combine | scan auto / wrong, grow | grow_combine |
|---|---|---|---|---|
| consignee_address | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| agent_name | 2 / 0 | 2 / 0 | 3 / 0 | 3 / 0 |
| destination_code | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| accounting_information | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| rate_class | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| prepaid_weight_charge | 1 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| **all** | 68 / 0 | 68 / 0 | 18 / 0 | 18 / 0 |

right: grow digital 119, scan 109; grow_combine digital 125, scan 109

## Stage 5: the template box as field association (`TEMPLATE_BOX_ASSOCIATION`)

A field's value now counts as associated with the field through its template box ("template_box") when all of these hold: the template's
anchors passed (type identification confirmed it), the alignment returned a fit, the field is not contested, its box text equals the value
(Stage 4's comparison, extension included) and it was not read through a text-layer registration shift. It replaces a label association
only where that failed because the heading was not found or the value was not under it; a label finding that the value sits under another
field's heading, or in an ambiguous place, is never overruled. Auto still needs everything else unchanged (`app/modules/eligibility.py`):
a value, two independent readers agreeing (the template reader and a page engine count as two; one engine alone never), grounded,
associated (label or template box), the validator rules of its risk level, no failed rule. A page read by one reader is still never auto.
The source ("label" | "template_box") is stored on the field's association and in the approval audit event.

| dev replay | right | auto | wrong at auto |
|---|---|---|---|
| Stage 0 baseline | 228 | 85 | 0 |
| grow + TEMPLATE_COMBINE (Stage 4) | 234 | 86 | 0 |
| grow + TEMPLATE_COMBINE + TEMPLATE_BOX_ASSOCIATION | 234 | **103** | **0** |
| grow_digital + TEMPLATE_COMBINE + TEMPLATE_BOX_ASSOCIATION | 234 | 101 | 0 |
| TEMPLATE_BOX_ASSOCIATION alone (needs TEMPLATE_COMBINE) | 228 | 86 | 0 |

Gate: wrong at auto stays 0. demo_50 is not measured: it has no saved page-engine reads (Stage 0).

Stage 4 -> Stage 5, per field where something changed (digital: 4 documents, scan: 4):

| field | digital auto / wrong, grow_combine | grow_combine_assoc | scan auto / wrong, grow_combine | grow_combine_assoc |
|---|---|---|---|---|
| awb_number | 0 / 0 | 1 / 0 | 1 / 0 | 1 / 0 |
| carrier | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| airport_of_destination | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| destination_code | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| flight_date | 2 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| declared_value_carriage | 2 / 0 | 3 / 0 | 0 / 0 | 0 / 0 |
| declared_value_customs | 3 / 0 | 4 / 0 | 0 / 0 | 0 / 0 |
| chargeable_weight | 3 / 0 | 4 / 0 | 3 / 0 | 3 / 0 |
| rate_charge | 3 / 0 | 4 / 0 | 2 / 0 | 2 / 0 |
| total_charge | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| prepaid_weight_charge | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| total_other_charges_agent | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| total_other_charges_carrier | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| executed_date | 2 / 0 | 2 / 0 | 0 / 0 | 2 / 0 |
| **all** | 68 / 0 | 83 / 0 | 18 / 0 | 20 / 0 |

right: grow_combine digital 125, scan 109; grow_combine_assoc digital 125, scan 109

Stage 0 -> Stage 5 (grow + both switches), per field where something changed:

| field | digital auto / wrong, crop | grow_combine_assoc | scan auto / wrong, crop | grow_combine_assoc |
|---|---|---|---|---|
| awb_number | 0 / 0 | 1 / 0 | 1 / 0 | 1 / 0 |
| carrier | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| shipper_address | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| consignee_name | 4 / 0 | 4 / 0 | 1 / 0 | 0 / 0 |
| consignee_address | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| agent_name | 2 / 0 | 2 / 0 | 2 / 0 | 3 / 0 |
| airport_of_destination | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| destination_code | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| flight_date | 2 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| declared_value_carriage | 2 / 0 | 3 / 0 | 0 / 0 | 0 / 0 |
| declared_value_customs | 3 / 0 | 4 / 0 | 0 / 0 | 0 / 0 |
| accounting_information | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| rate_class | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| chargeable_weight | 3 / 0 | 4 / 0 | 3 / 0 | 3 / 0 |
| rate_charge | 3 / 0 | 4 / 0 | 2 / 0 | 2 / 0 |
| total_charge | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| prepaid_weight_charge | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| total_other_charges_agent | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| total_other_charges_carrier | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| executed_date | 2 / 0 | 2 / 0 | 0 / 0 | 2 / 0 |
| **all** | 67 / 0 | 83 / 0 | 18 / 0 | 20 / 0 |

right: crop digital 119, scan 109; grow_combine_assoc digital 125, scan 109

## Stage 6: batches with a chosen template

A batch uploaded with a template chosen (`type_hint`) used to lose a page that failed that template's anchors when the page engines could not
read it: it was refused with a new-template request. Now:

* every such page is marked on its result: `page_meta.template_hint = {"requested": <template id>, "status": "no_match"}` (and
  `"matched"` when it did match);
* in page_first mode the page engines read it as any unmatched page (as before, now marked);
* when they cannot (page mode off, no engine answered), `TEMPLATE_HINT_FALLBACK=1` identifies the page again as if no template had been
  chosen and reads it with whatever template matches; off, it is refused as before;
* Results lists `template_hint` and `set_aside` for each result, `GET /results?set_aside=true|false` filters on it, and the Results screen
  shows a "Template: no match" badge and a "Set aside" view.

The v1 API and the JSON export are unchanged (decided: Results only). Approval is unchanged; tests cover a mixed batch
(`tests/test_template_hint.py`).

## Stage 7: template designer

* Each field has a "value can run over several lines" checkbox (`multiline`), kept on save with every other attribute (validator, checksum,
  from_field, extract_pattern, squash_spaces, optional).
* "Test on sample" sends the boxes being drawn and the sample image to `POST /templates/test-assign` (access rule `templates:write`;
  nothing is stored), which runs the page word layer and `box_assign` on the sample. The designer draws each field's grown region (blue
  dashes), the words read past the drawn box (amber) and words two boxes both reach (red), and lists what each field reads.
* Checked in the browser on a synthetic demo_50 page at 200 dpi with the `air_waybill_bkk` boxes: 17 of 31 boxed fields read, 2 contested.
  The page-wide Tesseract read misses small print, as Stage 3 found for scans; a 120 dpi sample read far less.

## Stage 8: Review screen

When the template scan ran, each result stores every field's region in `page_meta.template_scan` (drawn box, grown box, flags; from the
page-first tiers, or from the template reader for a page read by it alone). The review evidence then highlights the region the value was read
from - the grown box, not the drawn one - and gives the drawn box, the flags and the association source beside it. Review shades the part of
the grown region outside the drawn box, outlines the drawn box, and says "Read past its drawn box", "Contested" and whether the value was tied
to its field by its printed label or by its template box. With `TEMPLATE_ASSIGN=crop` nothing is stored and the evidence is as before.
Checked in the browser on a synthetic page whose shipper address grew past its box.

## Stage 9: final measurement (commit aebc4d6)

A last fix came out of timing this stage: on scans, broken and doubled rulings let a "cell" enclose half the page, so growth and the 3x
re-read could take a whole block of the form as one value. A ruled cell now counts only when it is close to its box
(`box_assign.plausible_cell`). Every number below is measured on that commit; the sections above keep the numbers of their own commits.

### (a) Template reader alone, crop vs grow

| | crop | grow | grow_digital (composed: grow on digital, crop elsewhere) |
|---|---|---|---|
| demo_50 digital, right of 792 | 608 | 619 | 619 |
| demo_50 scan, right of 594 | 92 | 90 | 92 |
| demo_50 photo, right of 264 | 16 | 10 | 16 |
| demo_50 all, right of 1650 | 716 | 719 | **727** |
| dev digital, right of 132 | 110 | 111 | 111 |
| dev scan, right of 132 | 28 | 24 | 28 |
| wrong at auto (one reader is never auto) | 0 | 0 | 0 |

| field | digital crop | digital grow | scan crop | scan grow | photo crop | photo grow |
|---|---|---|---|---|---|---|
| accounting_information | 11 | 10 | 4 | 3 | 1 | 1 |
| agent_iata_code | 10 | 11 | 3 | 3 | 1 | 0 |
| agent_name | 16 | 18 | 4 | 4 | 0 | 0 |
| airport_of_departure | 17 | 16 | 2 | 3 | 1 | 1 |
| airport_of_destination | 17 | 23 | 0 | 1 | 1 | 1 |
| awb_number | 23 | 23 | 6 | 8 | 2 | 2 |
| carrier | 22 | 22 | 9 | 8 | 2 | 1 |
| chargeable_weight | 23 | 23 | 3 | 3 | 0 | 0 |
| charges_code | 22 | 20 | 2 | 3 | 1 | 0 |
| consignee_address | 5 | 7 | 0 | 0 | 0 | 0 |
| consignee_name | 7 | 7 | 1 | 2 | 0 | 0 |
| currency | 20 | 22 | 1 | 3 | 0 | 0 |
| declared_value_carriage | 20 | 22 | 1 | 1 | 1 | 0 |
| declared_value_customs | 20 | 23 | 1 | 2 | 0 | 0 |
| destination_code | 22 | 23 | 2 | 1 | 1 | 0 |
| executed_date | 18 | 20 | 3 | 2 | 2 | 1 |
| executed_place | 20 | 19 | 3 | 2 | 2 | 2 |
| first_carrier_code | 20 | 20 | 3 | 2 | 1 | 1 |
| flight_date | 23 | 22 | 0 | 1 | 0 | 0 |
| gross_weight | 22 | 16 | 1 | 0 | 0 | 0 |
| hs_code | 23 | 24 | 11 | 5 | 0 | 0 |
| invoice_reference | 20 | 23 | 11 | 9 | 0 | 0 |
| nature_of_goods | 24 | 24 | 8 | 6 | 0 | 0 |
| pieces_rcp | 23 | 19 | 1 | 1 | 0 | 0 |
| prepaid_weight_charge | 23 | 23 | 0 | 3 | 0 | 0 |
| rate_charge | 24 | 24 | 2 | 1 | 0 | 0 |
| rate_class | 22 | 21 | 1 | 1 | 0 | 0 |
| shipper_address | 7 | 9 | 0 | 1 | 0 | 0 |
| shipper_name | 9 | 9 | 1 | 2 | 0 | 0 |
| total_charge | 24 | 24 | 1 | 2 | 0 | 0 |
| total_other_charges_agent | 18 | 18 | 2 | 1 | 0 | 0 |
| total_other_charges_carrier | 18 | 18 | 3 | 3 | 0 | 0 |
| total_prepaid | 15 | 16 | 2 | 3 | 0 | 0 |

Dev (8 documents; right of 4 per kind):

| field | digital crop | digital grow | scan crop | scan grow |
|---|---|---|---|---|
| awb_number | 3 | 3 | 1 | 2 |
| carrier | 3 | 3 | 2 | 2 |
| shipper_name | 4 | 4 | 0 | 0 |
| shipper_address | 3 | 4 | 0 | 0 |
| consignee_name | 4 | 4 | 1 | 0 |
| consignee_address | 4 | 4 | 0 | 0 |
| agent_name | 4 | 4 | 2 | 3 |
| agent_iata_code | 4 | 4 | 0 | 0 |
| airport_of_departure | 4 | 4 | 0 | 0 |
| airport_of_destination | 4 | 4 | 2 | 1 |
| destination_code | 4 | 4 | 1 | 0 |
| first_carrier_code | 3 | 3 | 0 | 0 |
| flight_date | 3 | 3 | 1 | 1 |
| currency | 4 | 4 | 0 | 0 |
| charges_code | 3 | 3 | 1 | 1 |
| declared_value_carriage | 3 | 3 | 0 | 0 |
| declared_value_customs | 3 | 3 | 1 | 0 |
| accounting_information | 3 | 3 | 0 | 0 |
| pieces_rcp | 3 | 3 | 0 | 0 |
| gross_weight | 3 | 3 | 0 | 0 |
| rate_class | 3 | 3 | 0 | 0 |
| chargeable_weight | 3 | 3 | 1 | 1 |
| rate_charge | 3 | 3 | 0 | 0 |
| total_charge | 3 | 3 | 0 | 0 |
| nature_of_goods | 3 | 3 | 1 | 0 |
| hs_code | 3 | 3 | 4 | 1 |
| invoice_reference | 3 | 3 | 4 | 4 |
| prepaid_weight_charge | 3 | 3 | 1 | 0 |
| total_other_charges_agent | 3 | 3 | 1 | 1 |
| total_other_charges_carrier | 3 | 3 | 0 | 0 |
| total_prepaid | 3 | 3 | 1 | 2 |
| executed_date | 4 | 4 | 0 | 2 |
| executed_place | 4 | 4 | 3 | 3 |

### (b) Full pipeline, dev replay (Qwen3-VL + GLM-OCR + template reader)

| dev replay | digital auto / wrong | scan auto / wrong | all auto / wrong | right |
|---|---|---|---|---|
| Stage 0 baseline (crop, switches off) | 67 / 0 | 18 / 0 | 85 / 0 | 228 |
| grow | 68 / 0 | 18 / 0 | 86 / 0 | 228 |
| grow + TEMPLATE_COMBINE | 68 / 0 | 18 / 0 | 86 / 0 | 234 |
| grow + TEMPLATE_COMBINE + TEMPLATE_BOX_ASSOCIATION | 83 / 0 | 20 / 0 | **103 / 0** | 234 |
| grow_digital + TEMPLATE_COMBINE + TEMPLATE_BOX_ASSOCIATION | 83 / 0 | 18 / 0 | **101 / 0** | 234 |

No photographs in the dev split. **demo_50 is not measured for the full pipeline**: there are no saved Qwen3-VL / GLM-OCR reads for it and no
GPU here (Stage 0), so its page_first runs would be the template reader capped at spot check.

Baseline -> grow + both switches, per field where something changed:

| field | digital auto / wrong, crop | grow_combine_assoc2 | scan auto / wrong, crop | grow_combine_assoc2 |
|---|---|---|---|---|
| awb_number | 0 / 0 | 1 / 0 | 1 / 0 | 1 / 0 |
| carrier | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| shipper_address | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| consignee_name | 4 / 0 | 4 / 0 | 1 / 0 | 0 / 0 |
| consignee_address | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| agent_name | 2 / 0 | 2 / 0 | 2 / 0 | 3 / 0 |
| airport_of_destination | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| destination_code | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| flight_date | 2 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| declared_value_carriage | 2 / 0 | 3 / 0 | 0 / 0 | 0 / 0 |
| declared_value_customs | 3 / 0 | 4 / 0 | 0 / 0 | 0 / 0 |
| accounting_information | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| rate_class | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| chargeable_weight | 3 / 0 | 4 / 0 | 3 / 0 | 3 / 0 |
| rate_charge | 3 / 0 | 4 / 0 | 2 / 0 | 2 / 0 |
| total_charge | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| prepaid_weight_charge | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| total_other_charges_agent | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| total_other_charges_carrier | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| executed_date | 2 / 0 | 2 / 0 | 0 / 0 | 2 / 0 |
| **all** | 67 / 0 | 83 / 0 | 18 / 0 | 20 / 0 |

right: crop digital 119, scan 109; grow_combine_assoc2 digital 125, scan 109

Baseline -> grow_digital + both switches:

| field | digital auto / wrong, crop | growdig_combine_assoc2 | scan auto / wrong, crop | growdig_combine_assoc2 |
|---|---|---|---|---|
| awb_number | 0 / 0 | 1 / 0 | 1 / 0 | 1 / 0 |
| carrier | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| shipper_address | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| consignee_address | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| agent_name | 2 / 0 | 2 / 0 | 2 / 0 | 2 / 0 |
| airport_of_destination | 1 / 0 | 2 / 0 | 0 / 0 | 0 / 0 |
| destination_code | 0 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| flight_date | 2 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| declared_value_carriage | 2 / 0 | 3 / 0 | 0 / 0 | 0 / 0 |
| declared_value_customs | 3 / 0 | 4 / 0 | 0 / 0 | 0 / 0 |
| accounting_information | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| rate_class | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| chargeable_weight | 3 / 0 | 4 / 0 | 3 / 0 | 3 / 0 |
| rate_charge | 3 / 0 | 4 / 0 | 2 / 0 | 2 / 0 |
| total_charge | 3 / 0 | 4 / 0 | 1 / 0 | 1 / 0 |
| prepaid_weight_charge | 1 / 0 | 1 / 0 | 0 / 0 | 0 / 0 |
| total_other_charges_agent | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| total_other_charges_carrier | 1 / 0 | 3 / 0 | 1 / 0 | 1 / 0 |
| **all** | 67 / 0 | 83 / 0 | 18 / 0 | 18 / 0 |

right: crop digital 119, scan 109; growdig_combine_assoc2 digital 125, scan 109

### (c) Causes on demo_50, template reader alone (`scripts/loop_taxonomy.py`)

| cause | crop: digital / scan / photo / all | grow: digital / scan / photo / all |
|---|---|---|
| ID | 0 / 33 / 66 / 99 | 0 / 33 / 66 / 99 |
| PRE | 0 / 59 / 118 / 177 | 0 / 64 / 124 / 188 |
| VAL | 103 / 21 / 3 / 127 | 111 / 21 / 3 / 135 |
| GATE | 505 / 71 / 13 / 589 | 508 / 69 / 7 / 584 |
| FMT | 2 / 17 / 0 / 19 | 8 / 20 / 0 / 28 |
| ML | 16 / 5 / 0 / 21 | 20 / 9 / 3 / 32 |
| LOC | 117 / 184 / 34 / 335 | 109 / 181 / 33 / **323** |
| REC | 49 / 86 / 7 / 142 | 36 / 80 / 5 / 121 |
| UNK | 0 / 118 / 23 / 141 | 0 / 117 / 23 / 140 |

LOC falls by 12, not clearly; ML and FMT rise (a grown value is longer, or the page-wide OCR formats it differently).

### (d) Time per document, template reader (in-process, nothing else running)

| seconds, median (mean, max) | crop | grow |
|---|---|---|
| digital, 24 pages | 0.07 (0.12, 0.6) | 1.9 (1.3, 2.1) |
| scan, 17 pages | 8.0 (8.8, 22.4) | 31.6 (30.7, 40.9) |
| photo, 6 pages | 12.1 (12.8, 17.2) | 43.5 (44.6, 51.6) |

An earlier grow run timed one scan at 10,288 s while four replays and the workers were running at once; it did not recur (slowest scan 41 s).
grow on a scan costs the page-wide Tesseract read, ruling detection and 3x re-reads of the cells the page words missed.

## Recommendation

**Adopted on 2026-12-18** as the default (configuration B) after the full-application run with verified DEV labels in
[template-ab-benchmark.md](template-ab-benchmark.md): 229 vs 225 right, 89 vs 73 auto, 0 wrong at auto. `TEMPLATE_ASSIGN=crop` with the
three other switches at `0` restores the earlier behaviour. The recommendation as written at Stage 9:

* `TEMPLATE_ASSIGN=grow_digital`. Text-layer pages gain (demo_50 digital 608 -> 619 of 792, dev 110 -> 111) for about 2 s per page; scans and
  photos lose accuracy and four times the time with `grow` (demo_50 scan 92 -> 90, photo 16 -> 10, dev scan 28 -> 24), so they keep crop.
* `TEMPLATE_COMBINE=1` and `TEMPLATE_BOX_ASSOCIATION=1`, with grow_digital: dev replay 85 -> 101 auto, 0 wrong at auto, 228 -> 234 right.
  This evidence is 8 documents with labels not yet verified by a second person; before turning them on, repeat the replay with the verified
  dev labels and measure demo_50 once saved page-engine reads exist.
* `TEMPLATE_HINT_FALLBACK=1`: it only reads pages that are refused today, and they are marked set aside; no approval rule changes.
* Keep `grow` (all pages) off.
