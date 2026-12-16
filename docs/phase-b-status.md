# Phase B status: GPU evaluation on the DEV set (2026-12-16)

**The DEV benchmark has run, on Kaggle (2x T4). These are development-set results from 8 documents, not a verified production benchmark,
and no default has been changed.** The held-out test set has not been opened or run; that happens once, after a configuration is chosen here.

Code tested: `1b390aa` (phase-a-preprocessing). No application code, prompt, threshold, scorer or default was changed for the run.
The generated reports, with the sections that quote real values removed, are in [`phase-b-results/`](phase-b-results/SUMMARY.md).
The full output (`phase_b_full.zip`, with every read value and `failures.csv`) holds data from real waybills and is shared privately, never committed.

## What was run

| item | value |
|---|---|
| Documents | DEV only: 8 waybills, 4 scans (01, 02, 06, 12) and 4 digital PDFs (08, 09, 10, 11), 34 pages; no photos in DEV |
| Labels | 264 (8 x 33 fields), every one checked by a person against the page image before the run, none changed from the draft |
| Repeats | 2 per configuration; both repeats gave identical field counts |
| Hardware | 2x Tesla T4, 15 GB each, driver 580.178.04, 4 CPUs |
| Ollama | 0.40.16, one server per card, `OLLAMA_CONTEXT_LENGTH=12288`, both models fully on GPU |
| Models | `qwen3-vl:8b-instruct` (`70e58e37beb1`), `glm-ocr` (`89d735dd9c07`, skeleton prompt) |
| Stages | probe 8 min, page engines 83, template 5, full app 190, sweep 150, synthetic robustness 77; crop reader (LoRA) switched off |

Deviations from the repository, all for the slower T4s: `BATCH_JOB_TIMEOUT` 600 -> 3600 s, engine `timeout_s` 120 -> 600 s, one Ollama server per GPU.
No call took longer than the production 120 s (0 of 132), so the timeout change did not rescue any read.

## Results (per repeat, out of 264 fields)

**Default configuration** (raw input, Qwen3-VL + GLM-OCR + template, all gates):

| | right | auto | wrong at auto | 95% upper bound on auto error |
|---|---|---|---|---|
| all | 227 (86.0%) | 156 (59.1%) | 1 | 3.0% |
| digital (132) | 119 | 102 | 0 | |
| scan (132) | 108 | 54 | 1 | |

**Each reader alone:** Qwen3-VL 227 raw / 225 preprocessed; GLM-OCR 152 / 150; template 138 (110 of 132 digital, 28 of 132 scan).
"Right" for the combination equals Qwen alone: the second reader and the template decide what is auto, not the value.

**Raw vs preprocessed input:** preprocessed Qwen loses 2 scan fields (225 vs 227) and adds one wrong-at-auto. That is two fields on eight
documents; it is not evidence either way. Keep raw as the default until a larger DEV set says otherwise.

**Gates (ablation on raw):** removing the agreement gate takes auto from 156 to 185 but wrong-at-auto from 1 to 18 (error bound 14.1%).
Removing rules or grounding alone adds auto (164, 180) without adding wrong-at-auto on this set; eight documents are too few to drop either.

**Full application (API + workers, 1 repeat):** raw 227 right, 153 auto, 0 wrong at auto; preprocessed 225, 152, 1. Mean 971-979 s per
document (p95 about 3000 s on the 13-page document), 0.12 documents/min. The template path alone: 64 s per document, 1.76 documents/min.

**Sweep (one setting changed at a time, raw, read once):**

| setting | right | s per page | documents/min | note |
|---|---|---|---|---|
| Qwen default | 227 | 126 | 0.47 | |
| `qwen_no_halves` | 225 | 65 | 0.91 | half the time, -2 fields: worth a repeat |
| `qwen_2_parallel` | 227 | 173 | 0.65 | +38% throughput, same accuracy |
| `qwen_q8` | 227 | 150 | 0.40 | slower, no gain |
| long edge 1280 / 1600 | 225 | 120-123 | 0.48 | no gain |
| GLM default / `glm_long_edge_1600` | 152 / 127 | 9 / 8 | 5.7 / 5.8 | long edge 1600 is worse |

**Synthetic robustness** (degraded copies of 08 and 12, 66 fields each; not accuracy): rotations of 90 and 270 degrees and blur hurt most
(42-50 right, 4-15 auto); wrong at auto stays at 0-1 in every transform for both modes. The generated table says "draft labels": the labels
were checked before the run, so that wording is stale.

## What went wrong

* **GLM-OCR failed on document 11 in every run** (66 of its wrong fields). Its reply held a quotation mark printed on the page, unescaped,
  so the whole reply was invalid JSON and the app counted GLM as down. Fixed in `bc7ba16` (a line-by-line fallback in `parse_reply`,
  used only after strict parsing fails, which refuses anything it cannot read exactly). Not yet measured on the GPU: once GLM reads that
  page, the two readers can agree there, so auto on document 11 may rise.
* **The one wrong-at-auto field** (raw, both repeats) is on document 06: `total_other_charges_agent`, which went auto with a value
  although the label is blank. With preprocessed Qwen input a second field on 06 also went auto wrongly: `accounting_information`,
  differing from the label only in printed quotation marks. A labelling convention is needed: are printed quotes part of the value?
* Most Qwen errors are reading the right text into the wrong field (34 per two repeats) and values not on the page (24), mostly on scans.

## Next

1. Review and merge `bc7ba16`; re-run the page engines and app stages on DEV to measure it.
2. Repeat `qwen_no_halves` and `qwen_2_parallel` with 2 repeats; adopt either only if accuracy holds.
3. Settle the quotation-mark convention for labels.
4. More DEV documents, and phone photos, before choosing; 8 documents give wide error bounds.
5. Then choose the configuration on DEV and run `scripts/run_final_test.py` on the held-out set, once.

## Earlier laptop check (2026-12-14)

Before the Kaggle run, serving and the full pipeline were checked on an RTX 3050 laptop (4 GB) with one non-DEV waybill: 757 tests passed,
GLM read a page in 66 s, Qwen needed 329 s (4 of 37 layers on the GPU). Findings for the CPU developer from that check still stand:
the handoff omits `export READER_ENGINES_FILE=config/reader_engines.json`; alternating modes over three repeats is unbalanced; the warm-up
document is also the first timed one (Ollama prompt cache); peak GPU memory is not recorded by `bench_vlm_input.py`. Details: `git show d67097b`.
