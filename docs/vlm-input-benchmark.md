# Benchmark: raw vs preprocessed input for the page engines (Phase B, needs the GPU)

Question: do Qwen3-VL and GLM-OCR read better from the page as ingested ("raw", the default) or from the same page after geometric corrections
("preprocessed")? **Nothing in this repo claims an answer yet.** Phase A (no GPU) built the switch and the measuring tools; this is the run that
decides, for whoever has the GPU.

## What the two modes are

`READER_VLM_INPUT` in `app/config.py` (environment variable of the API and the workers):

| | raw (default) | preprocessed |
|---|---|---|
| page with a text layer (native PDF) | as rendered | as rendered (never touched: it is upright by construction) |
| scan / photo | the page turned upright if Tesseract OSD is confident (`ORIENTATION_*`), otherwise as ingested | the same upright page, then `preprocessing.preprocess_for_vlm`: page flattened (perspective) or deskewed, resolution normalised |
| kept | | colour, text, table lines (no denoise, no binarising, no ruled-line removal, no CLAHE) |

The orientation fix is not part of the comparison: it applies to both modes (and to the template path and the stored review image) unless
`ORIENTATION_CORRECTION=0`. Both engines always get the **same bytes**. What was done to each page is stored with its result
(`GET /results/{id}/page`: `vlm_input.mode`, `.applied`, `.changed`, `.used`).

Grounding, the AWB rules, reader agreement and auto-approval are identical in both modes. Only the pixels the models see differ.

## Before you start (CPU, a few minutes)

**1. A fresh database with the templates in it.** Page mode takes its field list and rules from the `air_waybill` template: on an empty database every
document is refused. A database that has been used for tests is no good either: every scanned page is tried against every template in it, and the test
database on the development laptop holds thousands (one page did not finish in over two minutes).

```bash
docker compose up -d postgres redis                       # published on 5433 and 6380, NOT the app's default ports
export DATABASE_URL=postgresql+psycopg://idp:idp@localhost:5433/idp_pipeline
export REDIS_URL=redis://localhost:6380/0
alembic upgrade head                                      # up to 0010 (page measurements, original pages, page words)
python scripts/seed_templates.py                          # once; use the same templates for every run
```

In PowerShell write `$env:DATABASE_URL = "..."` and `$env:REDIS_URL = "..."` instead of `export`.

**2. The models**, served behind an OpenAI-compatible endpoint: `qwen3-vl:8b-instruct` (not the default `qwen3-vl:8b` tag, which is the thinking variant
and returns nothing) and `glm-ocr`. Point `config/reader_engines.json` (or `READER_ENGINES_FILE=...`) at your server; the URL ends in `/v1`. See
`docs/preflight.md` for how the lab host did it.

**3. Check, then smoke-run:**

```bash
python scripts/bench_vlm_input.py --check                 # dataset, labels, database schema and template, Redis, both engines answering
python scripts/bench_vlm_input.py --set dev --docs 08,12 --workers 1 --out-dir data/smoke    # two documents, both modes, not scored
```

`--check` prints a `PROBLEM:` line per thing to fix, or `ok`. The smoke run should show `2/2` documents completed in both modes.

## Datasets

**dev** (real documents; the accuracy comparison). `data/eval_real/dev/`, not in git:

* `manifest.json`: `[{"doc_id": "01", "file": "01.pdf", "kind": "scan"}, ...]` with `kind` one of `digital`, `scan`, `photo`;
* the files themselves (PDF, PNG, JPG);
* `labels.csv`: `doc_id,field_id,value,verified_by` for all 33 fields of every document, and `<doc_id>.png` (page 1 as an image) for the scorer's grounding text;
* currently 8 documents (4 digital, 4 scan, **no photos**), labels **unverified** drafts. Adding real phone photos and skewed scans, with labels written by
  a person reading the image, matters more than any script here: only 4 scans can differ between the modes today, because native PDFs are never touched.

**robustness** (synthetic; never accuracy). `python scripts/make_robustness_set.py` writes `data/eval_robustness/`: every dev page rotated 90/180/270,
skewed 3 and 7 degrees, photographed on a dark table, blurred, darkened, halved in resolution. Each is a known transform of a real page, scored against its
source's draft labels. Its table says SYNTHETIC - NOT ACCURACY and must not be pasted into `docs/reader-results.md` beside real results.

`data/eval_real/test/` is refused by every script here. It belongs to `scripts/run_final_test.py`, once.

## The run

```bash
python scripts/bench_vlm_input.py --set dev --repeats 3 --warmup --workers 2
python scripts/make_robustness_set.py
python scripts/bench_vlm_input.py --set robustness --warmup --workers 2
```

Per mode and repeat it starts its own API and workers (ports 8200+, Redis databases 1+, a job queue of its own), posts the set once, and writes
`data/eval_real/results/vlm_input/<set>_<mode>_<repeat>.json` plus `summary_<set>.md`. Modes alternate in order between repeats. `--warmup` sends one
document first so loading the model is not in the timing. Page 1 of each document is scored (as everywhere in `scripts/score_real.py`).

The script stops rather than give a mixed-up result: if a port it needs is busy, if a finished document records a different input mode from the one
asked for, or if a run is not done within `--timeout-min` (default 60).

Use the same machine, GPU, `--workers` and model settings for every run, and nothing else on the GPU while it runs: latency is only comparable under those conditions.

## What to report

From `summary_dev.md`, per mode and repeat: **fields right**, **% auto (coverage)**, **auto precision** (auto fields that are right / auto fields), **wrong at auto**,
hallucinations, and **latency** (median and p90 seconds per document, seconds per page). Also report:

* the spread of the same mode across repeats: the model is not deterministic, and with 8 documents the spread is wide. A difference between the modes inside
  that spread is noise;
* how many of the 8 documents the preprocessing actually changed (`vlm_input.changed` in the per-document JSON): the native PDFs are identical by design, so
  the comparison rests on the scans;
* that the labels are unverified, and that no photos were in the set.

Do not write "preprocessing improves accuracy" unless the numbers exceed that spread on real documents. A good outcome can equally be "no measurable
difference, keep raw": the preprocessing costs CPU time, and raw is the default.

## Settings worth sweeping afterwards (optional, dev only)

* `ORIENTATION_MIN_CONFIDENCE` (default 1.5, uncalibrated): `0`, `1.0`, `1.5`, `3.0` on the robustness set's `rot*` transforms and on upright pages (`app/config.py`,
  `docs/page-quality.md`).
* `QUALITY_*` advisory flag thresholds: they flag pages for a person's attention only; use `scripts/quality_report.py` on real pages to set them from data.

## Rules that still hold

Real documents only for any reported accuracy; synthetic pages only in the robustness table and the unit tests. Tune on dev only. Never lower a threshold or change
the scorer to raise a number. Leakage (anything from a test document reaching code, constants, prompts or a decision) goes in `docs/run-questions.md`, and that line of work stops.
