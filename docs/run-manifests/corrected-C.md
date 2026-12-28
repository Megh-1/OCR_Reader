# Run manifest: corrected configuration C (DEV, staging check on Kaggle)

The staging check of corrected C on the target host. Aggregate numbers only. Everything below comes from the run log of the
Kaggle notebook and the archive it was given. Where neither says, the entry is **unknown**. Nothing was filled in from memory.

| | |
|---|---|
| Run date | 2026-12-28. Queued about 2 h for a GPU slot, then ran 3625 s (60 min); the DEV pass took 57 min. |
| Where | Kaggle, private notebook `awb-corrected-c-staging`, version 1, 4 CPUs, 2 x Tesla T4 (15360 MiB each, driver 580.178.04) |
| Repository commit | `f073677d7556d0b48d3a2a5f4188eab507a43c40` (branch `hitansh/day1-baseline`: `main` at `aaa526b` plus the hallucination split of PR #24) |
| Code archive | `git archive` of that commit (`app`, `config`, `scripts`, `alembic`, `alembic.ini`, `requirements-lock.txt`), sha256 `d9e02565ebf1fa68a5ad7cd3d04bd3834a22399c20c56be069d165b9346d7ad3`, embedded in the notebook |
| Data | Kaggle dataset `hitanshthakkar/ocr-phase-2-gpu`; `prepare-data` passed the verified DEV coverage check; 8 documents, 34 pages |
| Built from | the Day 6 notebook (`awb-day6-routing.ipynb`), same programs, models and servers; page routing removed, one pass only |
| Benchmark command | `scripts/bench_vlm_input.py --set dev --modes raw --repeats 1 --warmup --workers 2 --timeout-min 200 --template-config C` on a fresh database seeded by `scripts/seed_templates.py --only air_waybill,air_waybill_routing,air_waybill_bkk,air_waybill_acn` |
| Scorer | `scripts/score_real.py --split dev --name C` (with the `unsupported_right` split) |

## Configuration C

The run printed these switches back after the pass, and a preflight asserted the last three are `1` before it started.

| Switch | Value |
|---|---|
| `TEMPLATE_ASSIGN` | `grow_digital` |
| `TEMPLATE_COMBINE` | `1` |
| `TEMPLATE_BOX_ASSOCIATION` | `1` |
| `TEMPLATE_HINT_FALLBACK` | `1` |
| `EXPAND_GOODS_CELL` | `0` |
| `TEXT_LAYER_FORMATTING` | `1` |
| `SECOND_READER_FALLBACK` | `1` |
| `LABEL_RULES` | `1` |
| `READER_PAGE_HALVES` | `0` |
| `READER_PAGE_ENGINES` | `page_qwen3vl,page_glmocr` (first is the primary reader) |
| Page input | `raw` |

Models: `qwen3-vl:8b-instruct` and `glm-ocr`, pulled fresh by Ollama 0.40.16 (from the Day 6 notebook). Model digests: **unknown**
(the notebook did not print them, and only aggregate files were kept).

## Result

| C | kind | docs | fields | right | % right | auto | % auto | wrong@auto | right-but-flagged | hallucinations (of which right) |
|---|---|---|---|---|---|---|---|---|---|---|
| | digital | 4 | 132 | 129 | 97.7 | 80 | 60.6 | 0 | 49 | 2 (1) |
| | scan | 4 | 132 | 108 | 81.8 | 19 | 14.4 | 0 | 89 | 46 (30) |
| | all | 8 | 264 | 237 | 89.8 | 99 | 37.5 | 0 | 138 | 48 (31) |

Run facts: status `ok` for all 8 documents; templates matched `air_waybill_bkk` 6, `air_waybill` 1, `air_waybill_acn` 1;
documents with an engine down 0; `seconds_total` 4158.7, `batch_seconds` 2129.5.

## What it shows

* It reproduces the reported 237/264 for C on our code and scorer. Against baseline B (229 right, 89 auto, 0 wrong at auto):
  +8 right, +10 auto, still 0 wrong at auto.
* Of 48 values not found on the page, 31 are right (the page check missed them); the other 17 are wrong and none of them went to auto.
* Scans are the weak side: 14.4% auto against 60.6% for digital, and 46 of the 48 unsupported values.
* This is DEV, which was tuned on, and 8 documents. 0 wrong in 99 auto decisions still allows a true rate up to about 3%
  (95%, rule of three). It is not an acceptance result; see `docs/acceptance-set.md`.

## Unknown

* Model digests (see above).
* Whether the label file in the Kaggle dataset is byte-identical to the local revision named in `baseline-B.md`.
