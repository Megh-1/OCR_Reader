# Fixes from the DEV error analysis

Measured 2026-12-20 on the DEV replay: configuration B, half-page reads off, the saved Qwen3-VL and GLM-OCR reads, the template reader
run in-process. 8 documents, 264 fields, counts only. **The local DEV labels are not verified.** Each change is off by default.

Baseline: 230 right, 100 auto, 0 wrong at auto (digital 124 / 81 / 0, scan 106 / 19 / 0).

## 1. A template for the form of DEV document 10 (`air_waybill_acn`)

**Cause.** Document 10 matched `air_waybill`, whose boxes were cut around the typed values of another print of the form.

* *Boxes:* on this form the cargo row sits 1.2% of the page lower, and amounts are right-aligned in wider cells, 4-9% further right. The
  boxes missed them.
* *Registration made it worse:* it moves boxes to where typed words are and counts every word of the text layer as typed. This PDF carries
  its printed headings as text too (635 words, against 158 on the other), so the cargo row moved up 3.5% onto the column headings, and
  `prepaid_weight_charge` moved up onto the totals row and read the piece count. Configuration B then preferred that text over a correct
  engine value.
* *Alignment* was not the cause: the printed labels fitted.

**Fix.** Its own template: every box is a printed cell, from the lines the PDF draws and the cells' headings, as in `air_waybill_bkk`. The
landmarks are words of known IATA headings only. It is recognised by "(Air Consignment note)", which scored 67 on this form and 0-37 on the
other seven DEV pages; `air_waybill` yields to it when both pass.

| digital, 132 fields | right | auto | wrong at auto | template reader alone |
|---|---|---|---|---|
| before | 124 | 81 | 0 | 112 |
| with `air_waybill_acn` | **128** | **84** | 0 | 130 |

Fixed: `prepaid_weight_charge` (right again, and now auto), `declared_value_carriage`, `declared_value_customs`, `flight_date`. Broken: none.
Every other DEV document keeps its template.

**Switch:** the template is optional. `seed_templates.py` writes it only when named: `--only air_waybill,air_waybill_routing,air_waybill_bkk,air_waybill_acn`.

**Limits.** The form was seen on one DEV document, the one it was built on. How it reads another document of this form is not known.

**Tried and dropped:** leaving heading words out of registration. It changed nothing on DEV once the form had its template, and lost 18 right
fields on the synthetic demo_50 digital pages (608 -> 590 of 792).
