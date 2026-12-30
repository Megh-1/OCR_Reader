# Optional local PaddleOCR

Keep `OCR_BACKEND=tesseract` for the pilot baseline. The experimental
`paddleocr` setting uses the PaddleOCR PP-OCRv6 small detection and
recognition weights (and a mobile text-direction classifier) packaged with
RapidOCR 3.10.1, running on CPU with ONNX Runtime. The wheel includes the
models. Inference needs no network, GPU or API key. The official
PaddlePaddle runtime is not required. RapidOCR 1.4.4 (PP-OCRv4) was dropped
because it does not install on Python 3.13, the image's Python; any accuracy
or speed seen with it does not carry over to these weights.

## Try it on synthetic images

Use an isolated environment with the project's requirements-lock.txt installed.
Reuse the locked headless OpenCV build to avoid installing a second cv2 provider.

```powershell
python -m pip install --no-deps -r requirements-paddleocr.txt
$env:TEST_PADDLEOCR = "1"
python -m pytest --noconftest -q tests/test_paddle_ocr.py
```

For local processes set `OCR_BACKEND=paddleocr` in the environment of both
API and workers and restart them. For Compose put `INSTALL_PADDLEOCR=1`
and `OCR_BACKEND=paddleocr` in the selected env file. Run
`docker compose up -d --build app worker` locally or use the pilot
Compose file and its env file with the same build and restart options.
Drain in-flight jobs before changing settings. To roll back, restore
`OCR_BACKEND=tesseract` and recreate both services. The package may stay
installed. Set the build argument back to 0 on the next rebuild to remove it.

## Scope and safety

- Native PDF text retains priority. The switch covers raster page words,
  grounding, heading regions and template crops. Orientation and template
  matching still use their existing routines. Page VLMs are unchanged.
- Missing or incompatible packages, inference errors, invalid boxes and empty
  reads fall back to Tesseract for that image. Initialization failures are
  cached until restart. The run metadata records the requested backend.
  Check startup/read warnings and run the smoke test before benchmarking.
  Each process counts attempted, successful, empty, failed and unavailable
  reads (`paddle_ocr.counters()`) and logs the counts and fallback share
  every 50 reads. A configured backend does not prove the model answered.
  The batch worker forks a child per job, so it resets the counts at the start
  of each job and logs that job's line when it ends (`PaddleOCR reads (job ...)`).
- Each read contributes at most one OCR result. Confidence is scaled to
  0–100 and is uncalibrated. Scans using this setting require human checks
  even after fallback or prior template trust. The deployed auto share for
  these scans is therefore zero by design.
- Compare with the same frozen pipeline on approved verified DEV pages.
  Split digital and scan results. Count correct fields, reviewed fields,
  auto approvals and wrong auto approvals, measure latency and memory, and
  inspect fallback frequency. Keep any hypothetical auto decisions separate
  from released results. Keep the switch off by default pending independent
  validation and a separately reviewed approval-policy change.

## Staging measurement (synthetic, 2026-12-30)

Built the runtime image with `INSTALL_PADDLEOCR=1` (rapidocr 3.10.1,
onnxruntime 1.32.0, Python 3.13) and ran it as a separate Compose project
with `OCR_BACKEND=paddleocr` for API and worker, on an internal-only network
(an outbound request from the app container failed). Laptop CPU, 4 cores
visible to Docker, 7.6 GiB RAM. Twelve synthetic pages; no real documents.

| Measure | Result |
| --- | --- |
| API cold start to healthy (includes migration) | 13–14 s |
| Worker start | about 10 s |
| First read in a fresh process (model load) | 3.5 s |
| Direct reads in the worker (`locate.page_words`) | 12/12 successful, 0 empty, 0 failed, fallback share 0.0 |
| Throughput, one process, direct reads | about 23 pages/min (2.6 s/page) |
| Peak RSS of that process | 720 MiB |
| Worker container during batches | peak CPU about 630% (several cores), peak 230 MiB in `docker stats` |
| Batch API, 12 pages, cold and warm | 12/12 completed, 24–30 pages/min |
| Missing models or version warnings | none from RapidOCR; only the existing fitz deprecation warning |

What this does not show: the synthetic pages matched no template, so the
batch path ended in `no_match` without calling OCR (the default page mode
with no page engines configured sends such a page to review). The batch
numbers therefore measure the pipeline around OCR, and only the direct reads
exercise PaddleOCR. Template crops and grounding on matched pages need the
real-form pages and belong to the DEV comparison. The counter line appears
only after 50 reads in one process, so a short smoke run shows no line; call
`paddle_ocr.counters()` in the process instead.
