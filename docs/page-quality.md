# Page preparation: orientation, quality measurements, the VLM image, the stored original (Phase A)

All CPU, no model. Code: `app/modules/page_prep.py` (called once from `pipeline.process_page`), `preprocessing.py` (the existing steps plus
`estimate_orientation`, `correct_orientation`, `preprocess_for_vlm`; nothing existing was changed), `page_quality.py`, `ingestion.normalize_image` (EXIF).

## Order of events for a raster page

1. **EXIF**, at ingestion: a phone photo tagged "display rotated" is turned (the PNG written afterwards has no EXIF).
2. **Orientation**, before the template path and the page-first path branch: Tesseract OSD (on a copy of 1600 px long edge, about 3 s) proposes 0/90/180/270. The turn is
   applied when its confidence is at least `ORIENTATION_MIN_CONFIDENCE`. The turn is exact (no resampling) and keeps the PNG's dpi. **Pages with a text layer are never turned
   or measured for skew.** When nothing is turned, every path gets the same bytes object as before: existing templates see exactly the pixels they saw.
3. **Measurements** (`page_quality.assess_page`), stored in `extraction_results.page_meta`.
4. Both paths read the upright page: pass 1 / pass 2 preprocessing and the template boxes, the page engines (raw: this page; preprocessed: this page through
   `preprocess_for_vlm`), and the stored **review image** (and so the review evidence: template boxes and located words are both fractions of that image, see `docs/review-evidence.md`).
5. The page **as ingested** is stored untouched in its own table (`page_originals`, migration 0009), apart from the review image.

## Orientation: what was measured

Tesseract OSD on the 7 real DEV pages it can read (the 8th is a sparse form), each at 0/90/180/270 degrees (28 cases, counter-clockwise rotations):

* its `rotate` value is the **clockwise** turn that makes the page upright (a page rotated 90 degrees counter-clockwise reports 90);
* the wrong proposals all had confidence <= 0.8, including one **on an upright page** (confidence 0.8, proposing a turn); the right ones were >= 1.1;
* so the default gate is 1.5: turning an upright page is a worse mistake than leaving a sideways one, which was refused or unreadable before.

This is 7 pages: the gate is UNCALIBRATED. It is sweepable (`ORIENTATION_MIN_CONFIDENCE`), `ORIENTATION_CORRECTION=0` switches the step off, and every page's proposal, confidence and
whether it was applied are stored, so a wrong turn can be found afterwards. Text of ordinary mixed case reads at confidence 13-16; a block of capitals (as on forms) is much weaker, which is why
forms sometimes get no turn at all. Blur does the same: on the synthetic robustness suite a 1.5 px blur lowers the confidence of a sideways page to about 1.0-1.1, under the gate, so it is left sideways (never turned the wrong way).

## Quality measurements and flags

On screen: a "Check scan" badge in the Results list and a note on the result, in Review "One by one" and in Review "By document". A turned page says so and
links to the page as uploaded. The "By field" and "Same value" review tabs show nothing.

Stored per page (`GET /results/{id}/page`; the Results list carries `quality_flags`):

| measure | meaning | clean real DEV pages (8) |
|---|---|---|
| `sharpness` | variance of the Laplacian at 1600 px long edge | 3.7k - 12k |
| `brightness` mean / p5 / p95 / contrast | grey levels | mean 233-242, contrast 113-203 |
| `est_dpi_if_a4`, `dpi_tag` | long edge / 11.69 in (assumes an A4 page); the file's own tag | 188-200 |
| `skew` angle, method | `preprocessing.estimate_skew_angle` (contour, Hough, OSD) | -0.4 to +0.7 degrees |
| `orientation` | proposal, confidence, applied | |

Advisory flags: `possibly_blurry`, `low_resolution`, `dark`, `low_contrast`, `skewed`, `rotated_to_upright`, `orientation_uncertain`. They are **notes for a person**. They never reject a
page, never stop it being read, and never change a field's tier (a test pins this: a clean and a blurred copy of a page, same readings, same tiers). The thresholds (`QUALITY_*` in
`app/config.py`) are UNCALIBRATED starting points taken from those clean pages and from how a Gaussian blur of 1 and 2 px moves sharpness (to 0.9-1.8k and 0.1-0.2k); no blurry, dark or
low-resolution *real* page was available. To set them from data: `python scripts/quality_report.py <folder of page images>` prints the distribution of every measure.
A page with a text layer gets its size and orientation record only: sharpness and skew of a vector render say nothing about a scan.

## The VLM image (READER_VLM_INPUT)

`raw` (default) or `preprocessed`; see `docs/vlm-input-benchmark.md`. `preprocess_for_vlm` reuses `detect_document_quad` + `four_point_transform` (page found: rotation, perspective and framing in
one warp) or `estimate_skew_angle` + `correct_rotation(expand=True)` (no page found: skew within `DESKEW_MAX_ANGLE_CORRECTION`), then `normalize_resolution`. The page stays colour; no denoise, binarise,
CLAHE or ruled-line removal. Caveat: `page_reader` still scales any page above 2000 px (2600 for the half reads) down, so resolution normalisation only matters for small pages.
The traditional OCR profile (`preprocess_image`: binarised anchors, CLAHE grey field image, optional rule removal) is unchanged and still feeds identification, the template boxes and Tesseract.

## Stored original

`page_originals` (one row per result, `ON DELETE CASCADE`): the page as ingested, kept for audit apart from the review image; never loaded with a result row.
`ORIGINAL_PAGE_MAX_LONG_EDGE_PX=2400` (the 200 dpi A4 renders are under it, so not downscaled) as a JPEG (quality 88), with the sha256 of the page as ingested and both sizes;
`0` keeps the bytes exactly (a PNG of several MB per page), `STORE_ORIGINAL_PAGE=0` stores nothing. `GET /results/{id}/original`. The upload itself is still dropped when a document finishes
(`batch_documents.payload`), so this is the only copy of the page. Expect roughly a few hundred KB per page more in Postgres.

## Tests

`tests/test_page_prep.py` (orientation with the real detector, VLM profile, flags, the bytes each engine receives in each mode, text-native pages, storage, highlight alignment),
`tests/test_bench_vlm_input.py`, and the separate `tests/robustness/` suite (synthetic degradations; `RUN_ROBUSTNESS=1`; pass/fail on a pipeline step, never an accuracy figure).
