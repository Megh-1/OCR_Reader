# Handoff to the GPU developer: raw vs preprocessed input (Phase B)

**Branch:** `phase-a-preprocessing` · **Code to test:** `99aea15ad8768a8fdf1eb4be7c7c5bf3e2ca220c`
(preprocessing: `2eb5446be8e4c65ccbd6a9b8e20e6d0fbf55951a`, review evidence on top of it: `99aea15ad8768a8fdf1eb4be7c7c5bf3e2ca220c`; only this note was added after that).

**The question:** do Qwen3-VL and GLM-OCR read AWBs better from the page as ingested (`raw`, the default) or after geometric correction (`preprocessed`)?
No answer exists yet. No real model has ever been run on this branch; everything was tested with a fake inference server.

Please keep `raw` as the default, and do not change the models, the prompts, the thresholds or the scorer for this run.

## 1. What to get from the project owner (not in git)

`data/eval_real/dev/`: 8 real documents, `manifest.json`, `labels.csv` and page images. These are real waybills: send them privately and never commit them.
`data/eval_real/test/` is not needed and must not be copied, opened or run.

No LoRA adapter is needed: the benchmark reads pages with the two page engines, and the template path covers the rest.

## 2. Environment

* Python 3.13 (developed on 3.13.13), Tesseract 5.5 with the `eng` and `osd` language data, Docker for Postgres 17 and Redis 7. On Linux also `libmagic1`.
  Node 22 only if you want the web UI.

```bash
git fetch origin && git checkout phase-a-preprocessing
python -m venv .venv && source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

## 3. Database (must be fresh)

```bash
docker compose up -d postgres redis                        # published on 5433 and 6380, not the app's default ports
export DATABASE_URL=postgresql+psycopg://idp:idp@localhost:5433/idp_pipeline
export REDIS_URL=redis://localhost:6380/0
alembic upgrade head                                       # 0009 and 0010 are new on this branch
python scripts/seed_templates.py                           # once
```

In PowerShell: `$env:DATABASE_URL = "..."`. (`idp`/`idp` is the local throwaway login from `docker-compose.yml`.)

Page mode takes its field list from the `air_waybill` template, so an empty database refuses every document. A database used by the tests holds thousands of
templates and each scanned page is tried against all of them. `scripts/seed_templates.py` on a new database is what you want.

## 4. Models

| engine | model | role |
|---|---|---|
| `page_qwen3vl` (primary) | `qwen3-vl:8b-instruct` | page reader. Not `qwen3-vl:8b`: that tag is the thinking variant and returns nothing |
| `page_glmocr` | `glm-ocr` | second page reader, for agreement |

`config/reader_engines.json` expects both on an OpenAI-compatible endpoint at `http://127.0.0.1:11434/v1` (Ollama's default port). The earlier runs used
Ollama 0.40.16 with a context length of 12288 (`OLLAMA_CONTEXT_LENGTH=12288`), on one GPU. Use the same, or say what you changed.

```bash
ollama pull qwen3-vl:8b-instruct
ollama pull glm-ocr
```

The script sets `READER_VLM_INPUT`, `READER_MODE=page_first`, both page engines, `READER_PAGE_HALVES=1` and `READER_CROP_ENGINE=template_path` itself
(a value already in your environment wins for all but the input mode, so unset leftovers).

## 5. Commands

```bash
# optional tests. Always give them the TEST database: with DATABASE_URL still pointing at the benchmark database they would fill it with test templates.
DATABASE_URL=postgresql+psycopg://idp:idp@localhost:5433/idp_pipeline_test python -m pytest -q

python scripts/bench_vlm_input.py --check                  # must print "ok"
python scripts/bench_vlm_input.py --set dev --docs 08,12 --workers 1 --out-dir data/smoke      # smoke run: 2/2 in both modes, not scored
python scripts/bench_vlm_input.py --set dev --repeats 3 --warmup --workers 2                   # the comparison
python scripts/make_robustness_set.py
python scripts/bench_vlm_input.py --set robustness --warmup --workers 2                        # synthetic, reported separately
```

Same machine, `--workers` and model settings for every run, nothing else on that GPU.

## 6. What comes out

In `data/eval_real/results/vlm_input/`:

* `summary_dev.md`: one row per mode and repeat: fields, right, % right, auto, % auto, auto precision, wrong@auto, hallucinations, median and p90
  seconds per document, seconds per page; then the spread of each mode across repeats.
* `summary_robustness.md`: right / auto / wrong@auto per transform and mode. **Synthetic: never quote it as accuracy.**
* `<set>_<mode>_<repeat>.json`:

```json
{"mode": "preprocessed", "repeat": 1, "batch_seconds": 0.0,
 "docs": {"<doc_id>": {"status": "ok | failed | refused", "template_id": "...", "reader": "...", "seconds": 0.0, "pages": 1,
                       "engines_down": [], "vlm_input": {"mode": "...", "applied": [], "changed": false, "used": "..."},
                       "quality_flags": [], "turned_cw": 0,
                       "fields": {"<field_id>": {"value": "...", "tier": "auto | spot_check | review", "confidence": 0.0}}}}}
```

Send back the two summaries and the JSON files, privately: the JSON holds values read from real documents.

Check before trusting a run: `engines_down` is empty for every document, and `vlm_input.changed` shows how many pages preprocessing really altered (native
PDFs are never touched, so only the scans can differ).

## 7. Known limitations

* The dev set is small (8 documents: 4 digital, 4 scan, no photos) and its labels are unverified drafts. A difference smaller than the spread between
  repeats of one mode is noise. "No measurable difference, keep raw" is a valid outcome.
* The orientation and page-quality thresholds are uncalibrated. Quality flags are advisory and reject nothing.
* Both modes share the orientation correction, so this run does not measure it.
* The review evidence needs Tesseract to find the words. Handwriting and poor scans often show "Location uncertain" and need individual review.
  It also adds one Tesseract pass per page at processing time, in both modes.
* Results stored before this branch have no recorded template boxes; their values are located by text.
* Python dependencies are not pinned.
* Seen once, not reproduced: a `pytesseract` access violation during template matching in a smoke run on Windows. If a document fails that way, rerun and report it.
* This is not a deployment: the access rules in `CLAUDE.md` (login, roles, audit, HTTPS) apply before anyone outside the team uses the app.

Background: `docs/vlm-input-benchmark.md` (the method), `docs/page-quality.md` (preprocessing), `docs/review-evidence.md` (the Review screen).
