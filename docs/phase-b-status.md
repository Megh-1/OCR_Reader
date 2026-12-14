# Phase B status: raw vs preprocessed input (2026-12-14)

**The benchmark has not been run. There is no accuracy result and no recommendation yet.** Serving, parsing and the full pipeline were checked with the two real
models on one waybill. What is missing is the DEV dataset and a GPU that holds Qwen3-VL.

Code tested: `99aea15` (checked out at `1b390aa`, which only adds the handoff note). No application code, prompt, threshold, scorer or default was changed.

## Environment of the check

| item | value |
|---|---|
| GPU | NVIDIA GeForce RTX 3050 Laptop, 4096 MiB, driver 617.14 |
| CPU, RAM | Intel i5-12450H (8 cores, 12 threads), 15.7 GB |
| OS | Windows 11 Home 10.0.26300; app, worker, Postgres 17, Redis 7 in Docker 29.5.3 |
| In the container | Python 3.13.18, Tesseract 5.5.0 (`eng`, `osd`), PyMuPDF 2.2, Pillow 13.0.0, numpy 2.5.5, SQLAlchemy 2.1.10, rq 3.1.0 |
| Ollama | 0.31.2 (**deviation**: earlier runs used 0.40.16), `OLLAMA_CONTEXT_LENGTH=12288` |
| `qwen3-vl:8b-instruct` | ID `70e58e37beb1`, 8.2B, Q4_K_M, 6.2 GB on disk, 7.5 GB loaded |
| `glm-ocr` | ID `89d735dd9c07`, 0.9B, F16, 2.7 GB on disk, 2.8 GB loaded |

## Results of the checks

| check | result |
|---|---|
| Test suite, container, separate test database | 757 passed, 40 skipped, 0 failed |
| Migrations and seed on a fresh database | done, 4 templates |
| `bench_vlm_input.py --check` | fails as the handoff is written, passes with `READER_ENGINES_FILE` set (below) |
| `glm-ocr`, one page read | valid reply in 66 s; 31% of the model on the CPU |
| `qwen3-vl:8b-instruct`, one page read | **timed out twice at the configured 120 s**; with a longer limit, valid reply in 329 s. 4 of 37 layers fit on the GPU |
| Smoke run, both engines, both modes | 4 of 4 completed, no engine down, no template-only fallback |

Smoke run: one waybill, as a digital PDF and as a page image turned by 1.5 degrees; not from the DEV set, not scored. Two deviations were needed on this laptop: engine
timeout 1500 s instead of 120 s, and `READER_PAGE_HALVES=0` instead of 1.

| input | mode | preprocessing applied | auto / spot check / review | minutes |
|---|---|---|---|---|
| digital PDF | raw | none | 31 / 0 / 2 | 7.1 |
| digital PDF | preprocessed | none (`text_native`) | 31 / 0 / 2 | 7.3 |
| skewed image | raw | none | 27 / 3 / 3 | 6.9 |
| skewed image | preprocessed | deskew -1.5 degrees, resolution (`changed: true`) | 27 / 3 / 3 | 6.9 |

All 33 values were the same in both modes. One waybill says nothing about which mode is better. Page words, page measurements and the original page were stored for all four.
Peak GPU memory was 3.8 GB of 4 GB.

## Findings for the CPU developer (nothing changed here)

1. **The handoff omits a required setting.** `READER_ENGINES_FILE` is empty by default, so `--check` reports both engines as "not in the engines file". Add
   `export READER_ENGINES_FILE=config/reader_engines.json` to sections 3 and 4.
2. **Three repeats are not balanced.** The modes alternate, so raw runs first in repeats 1 and 3, preprocessed only in repeat 2. Four repeats would balance it.
3. **The warm-up document is also the first timed one.** Ollama can reuse its cached prompt for an identical request (seen here: 1 prompt token evaluated instead of about 4,400), so
   that document's time may be too low, in both modes. This affects latency, not accuracy.
4. **Peak GPU memory is not recorded by the script.** Sample `nvidia-smi` on the GPU host during the run.
5. A batch job is stopped after 600 s (`BATCH_JOB_TIMEOUT`). At this laptop's speed the default half-page reads would probably exceed it.

## What is needed to run it

* `data/eval_real/dev/` from the project owner, privately. Its labels must be checked by a person against the page images and frozen first; otherwise every figure is provisional.
* A GPU that holds both models at once. They load at 7.5 GB and 2.8 GB here, so 12 GB is the bare minimum and 16 GB or more is sensible with two parallel requests.

Then, after sections 2 to 4 of `docs/handoff-gpu.md`:

```bash
export READER_ENGINES_FILE=config/reader_engines.json
python scripts/bench_vlm_input.py --check
python scripts/bench_vlm_input.py --set dev --docs 08,12 --workers 1 --out-dir data/smoke
python scripts/bench_vlm_input.py --set dev --repeats 3 --warmup --workers 2
python scripts/make_robustness_set.py
python scripts/bench_vlm_input.py --set robustness --warmup --workers 2
```

If the app runs in Docker and Ollama on the host, use a copy of the engines file with `host.docker.internal` instead of `127.0.0.1`.
