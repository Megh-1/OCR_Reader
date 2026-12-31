# Corrected C on verified DEV

Eight documents, four digital and four scans, with 33 fields each. Full-page
Qwen3-VL and GLM-OCR, Tesseract or native text, ACN seeded, halves and goods
cell expansion off. Same documents in all runs. Development evidence only.

| Input | Correct before review | Automatic | Wrong among automatic | Misses |
| --- | ---: | ---: | ---: | ---: |
| Digital | 129/132 | 80/132 | 0/80 | 3 |
| Scan | 108/132 | 19/132 | 0/19 | 24 |
| All | 237/264 | 99/264 | 0/99 | 27 |

## Which fields failed?

The private second-reader run v6 (C) and two OCR comparison runs v10 and
v11 (Tesseract) have identical per-field counts of correct, automatic and
incorrect automatic decisions across all 33 fields and both input kinds.
The table subtracts each correct count from four. The other 20 fields had
zero misses. Aggregate agreement across runs cannot establish that each
individual prediction was identical.

| Field | Digital misses | Scan misses | Total |
| --- | ---: | ---: | ---: |
| nature_of_goods | 1 | 3 | 4 |
| agent_iata_code | 0 | 3 | 3 |
| airport_of_departure | 0 | 3 | 3 |
| charges_code | 0 | 3 | 3 |
| destination_code | 0 | 2 | 2 |
| flight_date | 0 | 2 | 2 |
| invoice_reference | 1 | 1 | 2 |
| rate_class | 0 | 2 | 2 |
| shipper_address | 0 | 2 | 2 |
| consignee_address | 0 | 1 | 1 |
| first_carrier_code | 0 | 1 | 1 |
| hs_code | 1 | 0 | 1 |
| total_other_charges_agent | 0 | 1 | 1 |
| **All** | **3** | **24** | **27** |

## What to investigate first

* The three scan fields agent IATA code, airport of departure and charges
  code account for nine misses. Test field-local reading with the heading
  and adjacent cell boundaries visible. Keep the auto gate unchanged.
* Eight misses are in definition-sensitive fields. The archived comparison
  explicitly flags legacy definitions for goods, HS codes, carrier and
  flight. Confirm those definitions independently before assigning blame to
  a reader. Excluding all four fields as a sensitivity check leaves 213/232
  correct, with 18 scan misses and one digital miss. Keep all 264 fields
  in the headline metric.
* The remaining ten misses cover addresses, destination code, reference,
  rate class and agent charges. Compare raw reader evidence with the final
  selection before deciding between alignment, field selection and rereading.
* All 27 misses were held for checking. Another 138 correct fields were also
  held. Post-review accuracy was not measured. The reported grounding
  diagnostic is a different quantity and cannot be added to the error count.
* The paired reader statistics include three digital and three scan cases
  of both page readers agreeing on an incorrect answer (including blanks).
  They do not identify the corresponding final decisions. Preserve independent
  grounding and ambiguity checks.

See [dataset isolation](dataset-isolation.md) for provenance and limitations.
