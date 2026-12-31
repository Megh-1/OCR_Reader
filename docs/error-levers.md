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

## 2. Whose characters are kept: two levers (`app/modules/page_tiers.py`)

* **`TEXT_LAYER_FORMATTING`**: on a text-layer page, when the template's box text and the engine's value are the same apart from formatting
  (`validators.same_after_normalising`: case, punctuation, spaces, number and date notation), the printed characters are the value. A real
  difference is untouched, and box text that fails the field's own rule is not taken.
* **`SECOND_READER_FALLBACK`**: when the primary engine's value fails the field's own rule (format, check digit, validator type, or a check
  on that field alone) and another page engine's value passes it, that value is kept. It is **always `review`** (`second_reader_used`): the
  readers disagree. It also clears no finding on another field and confirms no other field through a cross-check.

Both run before the tier decision, so every rule and check sees the value that is kept. Fixes and breaks over all 264 fields:

| on top of configuration B | right | auto | wrong at auto | fixes | breaks |
|---|---|---|---|---|---|
| nothing | 230 | 100 | 0 | | |
| `TEXT_LAYER_FORMATTING` | 232 | 102 | 0 | 2 | 0 |
| `SECOND_READER_FALLBACK` | 234 | 100 | 0 | 4 | 0 |
| both | 236 | 102 | 0 | 6 | 0 |
| **both, with `air_waybill_acn`** | **239** | **105** | 0 | 5 (one is already fixed by the template) | 0 |

Fixed by formatting: `accounting_information`, `shipper_name` (digital). Fixed by the second reader: `currency`, `hs_code`,
`agent_iata_code` (scan), and `declared_value_customs` (digital) when the form has no template of its own.

**Limits.** The levers were chosen on these same 8 documents, so confirm them on others.

**Switches:** both default to `0` in app/config.py, `.env.example` and `deploy/`. Measuring scripts: `--template-config C` is B with the levers on.

## 3. Verified DEV comparison and the goods contract

At eae5dc8 the full GPU run recorded 233/264 correct with 0 wrong out of 98 automatic decisions for B_ACN.
Old C scored 230/264 with 2 wrong out of 97, both HS codes. Each alternative second reader also approved
three incorrect goods descriptions. All eight verified references use a single code and separate goods text.
These aggregates cannot identify every individual reading error. Current C keeps the original goods definitions.
See [label rules](label-rules.md) and rerun on the same verified DEV split.

### Historical local replay before the verified comparison

The following notes reflect the proposed expanded contract and earlier local labels only.

The rules make 13 of the 264 DEV label rows out of date: all 8 `nature_of_goods`, 4 `hs_code` and 1 `first_carrier_code`. Labels come from
people, so they were **not** changed; `data/eval_real/dev/relabel_label_rules.csv` (local) lists the rows to read again. Until then only
the other 251 rows can be scored. With `air_waybill_acn`:

| with `air_waybill_acn` | right of the 251 rows whose label is still valid | auto of those 251 | wrong at auto, all 264 rows |
|---|---|---|---|
| configuration B | 227 | 97 | 0 |
| B and the label rules | 229 | 97 | 0 |
| configuration C (B, both levers and the label rules) | **233** | **99** | 0 |

On their own the rules fix `flight_date` and `accounting_information` (scan). They break no row whose label is still valid. Five rows that now
score wrong (3 `nature_of_goods`, 2 `hs_code`) are all among the 13 to read again.

A tariff-code list that a rule put together from the goods text is never `auto` (`completed_by_label_rule`). Without that cap one such list
was approved: three codes, where the outdated label holds only the first.

**Cost:** six fields go from auto to a person, all among those 13 rows (3 `nature_of_goods` on digital pages, 3 `hs_code`), because the saved
engine reads were made with the old question: they hold only the description and, mostly, one code. The new question (`DocumentType.output_rules`) has **not been measured**: that needs a GPU run. On scans the whole
goods text depends on it.

## 4. Candidate selector (V14 Day 2)

`CANDIDATE_SELECTOR` (`app/modules/candidate_selector.py`, used in `page_tiers.tier_fields` after the template step) generalises
`SECOND_READER_FALLBACK`. For each field the values of the primary and the other **page** engines are grouped (equal after the field's own
normalising); a blank or missing value is no vote and never a candidate. A candidate is **supported** when it passes the field's rule, is
grounded on the page, and is associated with the field: under its own heading (`layout.associate`), or in the field's own box of a
matched, aligned, uncontested template whose box text equals it. Crop reads and the template's box text are evidence, never candidates.

The primary is kept unless it is unsupported and exactly one other candidate is supported (`only_supported`). Otherwise the reason is
`single_candidate`, `primary_supported`, `ambiguous` (two or more supported) or `none_supported`. A changed value is **always `review`**
(`candidate_selected`) and confirms nothing else, so the selector can never add an auto field.

| mode | responses | read trace |
|---|---|---|
| `off` (default, A, B, C) | unchanged | nothing |
| `shadow` (`--template-config C_SHADOW`) | identical to `off` | `stages.selector`, `selector_reasons`, and candidates for contested fields |
| `on` (`--template-config C_SELECT`) | the selected value, for review | as shadow |

`scripts/trace_report.py` counts `post_template -> selector` transitions (all fields, blank labels, printed labels) and fills, false fills,
erasures and changes. **Not measured:** the decision needs the DEV GPU run (C control against C_SHADOW and C_SELECT); no number here.

## 5. Targeted crop reread (V14 Day 3)

`CROP_REREAD` (`app/modules/crop_reread.py`, called from `page_tiers.tier_fields` after the selector) reads one field's own cell once more
with the **primary** page engine. It is a correlated read of the same model, never an independent vote.

* **Trigger**, only on measurable uncertainty: another page engine gave a different non-blank value (`disagreement`), or the primary's
  value is not on the page (`ungrounded`). The field must be placed reliably by the matched template (anchors found, alignment fitted, the
  field assigned and not contested); otherwise it takes its normal review. A field already replaced by the fallback or the selector is
  not reread. Any field may trigger: rate class, destination and departure airport are only the test priorities, not an allowlist.
* **Crop**: the field's box joined with its heading when that is close above or left of it, padded so the cell ruling shows, cut from the
  full-resolution image the template boxes are on (not the downscaled page the engines saw), and enlarged with LANCZOS to a 1000 px long
  edge (at most 3x). There is no new PDF render at a higher DPI.
* **Read**: one call (`max_attempts=1`), the field alone, in the wording of the engine's page read, no normalising: punctuation, leading
  zeros and decimals stay as read. After a timeout or a lost connection no further reread is sent for that page.
* **Kept** only where the current value is not supported (rule, grounded, associated, as for the selector) and the reread's is. A blank,
  failed or equal reread changes nothing. A kept value is always `review` (`crop_reread`) and confirms no other field.

| mode | responses | read trace |
|---|---|---|
| `off` (default, A, B, C) | unchanged, no extra call | nothing |
| `shadow` | identical to `off`; the extra read is made | `rereads` (trigger, value, attempts, seconds, size sent, kept) and `stages.reread` |
| `on` (`--template-config C_REREAD`) | the kept value, for review | as shadow |

`scripts/trace_report.py` counts triggers by kind, calls, failures, kept values, fixes and regressions against the labels, and the seconds
the rereads added; the page record's `peak_rss_mib` is the memory figure. **Not measured:** needs the DEV GPU run (C control against
C_REREAD); no number here.
