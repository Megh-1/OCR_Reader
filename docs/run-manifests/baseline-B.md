# Run manifest: baseline B (DEV, full application)

The run every later number is compared with. Aggregate numbers only. Everything below comes from the saved outputs of the Kaggle run
(`phase_c_template_ab_full.zip`: `environment.json`, `run_config.json`, `app/template_ab_settings.json`, `reader_engines.json`, `logs/setup.log`,
`logs/postgres.log`, `logs/redis.log`, `pip_freeze.txt`, `report/template_ab.md`), the notebook `phase-c-template-ab.ipynb`, and
`docs/template-ab-benchmark.md`. Where none of them says, the entry is **unknown**. Nothing was filled in from memory.

| | |
|---|---|
| Run date | 2026-12-17 (the database and Redis logs start at 13:08 UTC). Stage `template_ab` took 113 min. |
| Where | Kaggle, private notebook `phase-c-template-ab`, 4 CPUs, 2 x Tesla T4 (15360 MiB each, driver 580.178.04) |
| Repository commit | `4da1f2ffc3ae4260f11455b2f55ecdccdf8c52c8` (merge of PR #9, 2026-12-17). It is 17 commits behind `main` today; PR #16 (B as default) and everything after it are not in this run. |
| Hash of data and scripts | `data_and_scripts_sha256` `408d63515abf0d31f1eb8e468f2dc40aad96e39cfb2471fc4e8a091a5a978371` (what the run was given; it does not name the label revision, see below) |
| Mode | `full`; stage `template_ab` only (all other stages switched off) |
| Benchmark command | `scripts/bench_vlm_input.py --set dev --modes raw --repeats 1 --warmup --workers 2` once per configuration, a fresh database seeded by `scripts/seed_templates.py` |

## Configuration B

| Switch | Value |
|---|---|
| `TEMPLATE_ASSIGN` | `grow_digital` |
| `TEMPLATE_COMBINE` | `1` |
| `TEMPLATE_BOX_ASSOCIATION` | `1` |
| `TEMPLATE_HINT_FALLBACK` | `1` |
| `READER_PAGE_HALVES` | `0` (halves off; main at this commit still defaulted to `1`, so the run set it) |
| Page input | `raw` (`--modes raw`): the page engines read the raw page, not the preprocessed one |
| `READER_MODE`, `READER_PAGE_NORMALISE`, `_SHARPER`, `_LAYER` | not set by the run; the defaults of the commit applied: `page_first`, `1`, `1`, `1` |
| Page engines | `READER_PAGE_ENGINES` default of the commit: `page_qwen3vl,page_glmocr`; first is the primary reader |
| Label rules, levers | not part of the repository at this commit (they come with PR #17) |

Configuration A (all four template switches off) was run in the same notebook; its numbers are in `docs/template-ab-benchmark.md`.

## Models and servers

| | |
|---|---|
| Primary page reader | `qwen3-vl:8b-instruct`, digest `70e58e37beb15464e19aa903dedb2cba828b89c0fb186f75ff2738c7347b96eb`, Ollama server on card 0 (port 11434) |
| Second page reader | `glm-ocr:latest`, digest `89d735dd9c07791953756edd275e5501464df61288b1cd5486c5c50c8c058b32`, Ollama server on card 1 (port 11435), `prompt_style` `skeleton` |
| Ollama | 0.40.16, `OLLAMA_CONTEXT_LENGTH=12288`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_KEEP_ALIVE=-1`, one server per GPU |
| Engine settings | `max_tokens` 4096, `timeout_s` 600 (repository default 120), `concurrency` 2, `connect_timeout_s` 10 |
| Quantisation of the two models | `qwen3-vl:8b-instruct` Q4_K_M (8.2B parameters, vision encoder 576M); `glm-ocr:latest` F16 (0.9B, vision encoder 434M). Read on 2026-12-28 with `ollama show` from a local Ollama whose model IDs (`70e58e37beb1`, `89d735dd9c07`) are the prefixes of the run's digests; the run itself did not record it |
| Crop reader | not used in this run |
| OCR | Tesseract 5.5.0 (English and OSD tessdata) |
| Other software | Python 3.13, PostgreSQL 17.6, Redis 7.4.7, pymupdf 2.2, opencv-python-headless 5.1.0.95, numpy 2.5.5, pydantic 2.14.4 (full list: `pip_freeze.txt` of the run) |

Other deviations from the repository, as the run recorded them: `BATCH_JOB_TIMEOUT` 600 to 3600 in the clone, engine `timeout_s` 120 to 600, one
Ollama server per GPU.

## Prompts, rendering, image size

| | |
|---|---|
| Prompt version | unknown: no prompt version id is recorded. The prompts are the ones in `app/modules/page_reader.py` and `app/schemas/document_types.py` at the commit above, with the "sharper" wording on (`READER_PAGE_SHARPER` default `1`) |
| PDF renderer | `PDF_RENDER_DPI` 200 (`app/config.py` at the commit). The renderer library is `pymupdf` 2.2 (imported as `fitz`) |
| Long edge sent to the page engines | 2000 px (`PAGE_MAX_LONG_EDGE_PX` in `app/modules/page_reader.py` at the commit; scaled down, never up). The run passed no `--long-edge`, so this default applied |
| Other long-edge settings in the commit | `OCR_TARGET_LONG_EDGE_PX` 2400, `ORIGINAL_PAGE_MAX_LONG_EDGE_PX` 2400 (stored copy), neither is the reader's input |

## Data

| | |
|---|---|
| Set | DEV, 8 documents: 4 digital, 4 scan. No photos. |
| Fields | 264 labels (8 x 33), 10 of them printed blank on the page; the setup log reports "labels checked by a person: 264/264" |
| Label file revision or date | unknown. Neither the run nor the notebook records one. The files of the Kaggle dataset the run read were created on 2026-12-15 (15:46 UTC), so the labels are that revision or older. `data_and_scripts_sha256` above identifies the data the run was given. The protected copy of the DEV labels (`dev_labels.7z`, file dated 2026-12-15) has SHA-256 `65540ca004d7a8e70c930bd5eb7ce884d84075435b182c453c7a6f5f2a46e22d`, 264/264 rows with `verified_by` filled; scored against the saved predictions it reproduces this run's result exactly (see Replay), so it is taken as the revision the run used |
| Repeats | 1 |
| Where the data may live | the private Kaggle dataset the run read. Hitansh confirmed on 2026-12-28 that the client's approval covers it; no other upload destination is approved |

## Result (from `docs/template-ab-benchmark.md` and `report/template_ab.md`)

| input | fields | right | % right | auto | % auto | wrong at auto | no match on the page | median s/doc |
|---|---|---|---|---|---|---|---|---|
| digital | 132 | 123 | 93.2 | 69 | 52.3 | 0 | 1 | 124.6 |
| scan | 132 | 106 | 80.3 | 20 | 15.2 | 0 | 46 | 968.1 |
| **all** | **264** | **229** | **86.7** | **89** | **33.7** | **0** | 47 | 153.8 |

"No match on the page" is the report's `hallucinations` column: a value with no fuzzy match (below 80) in the page's text layer or Tesseract OCR. On
scans it also counts OCR misses. All 8 documents completed; no engine gave no answer for page 1. Seconds per page: 125.1.

## Replay with both scorers (2026-12-28)

The saved predictions (`phase_c_template_ab_full`, `app/{A,B}/r1/dev_raw_1.json`) rescored locally against the labels above, once with the
pre-correction template set and once with `air_waybill_acn` added (commit `eae5dc8`). The hallucination check was not rerun (no page images in
the archive); every other count is shown.

| arm | templates matched | scorer | fields | right | auto | wrong at auto |
|---|---|---|---|---|---|---|
| A | air_waybill, air_waybill_bkk | pre-ACN | 264 | 225 | 73 | 0 |
| A | air_waybill, air_waybill_bkk | corrected | 264 | 225 | 73 | 0 |
| B | air_waybill, air_waybill_bkk | pre-ACN | 264 | 229 | 89 | 0 |
| B | air_waybill, air_waybill_bkk | corrected | 264 | 229 | 89 | 0 |

No document matched the ACN template (it did not exist at this commit), so the scorer correction alone moves baseline B by zero. The later
233 (B with ACN) and 237 (C) came from new reads with new code, not from rescoring; the four-field step from 229 to 233 is a prediction change.

## Unknown

* Prompt version id.
* Whether the Kaggle dataset's label file is byte-identical to the protected copy: it reproduces the result exactly, but the run recorded no label digest.
* Whether `READER_PAGE_NORMALISE`, `_SHARPER`, `_LAYER` were set in the Kaggle environment: the notebook does not set them, so the commit's defaults are assumed.
* The exact Kaggle container image.
