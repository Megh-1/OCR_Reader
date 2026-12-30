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
