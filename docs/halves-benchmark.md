# Half-page reads on or off: full application on DEV (2026-12-17)

Aggregate numbers only. Per-document results stay in the private Kaggle notebook output (and `C:\secure\phase-b`).

**What ran.** Code at `83128db` (head of `phase-c-pilot-readiness`, now in main: GLM parser fix and the current approval
rules). Full application, raw input, the 8 DEV documents (4 digital, 4 scanned) against the verified labels; every document x
33 fields counts, missing or failed = wrong. Two repeats per configuration, order halves r1, no halves r1, no halves r2, halves r2.
Kaggle, 2 x T4, one Ollama server per GPU (`qwen3-vl:8b-instruct`, `glm-ocr`). Models, prompts, thresholds and the scorer are
unchanged; the held-out set was not touched. Total 297 min.

| configuration | repeat | input | fields | right | % right | auto | % auto | wrong@auto | not on page* | median s/doc | s/page |
|---|---|---|---|---|---|---|---|---|---|---|---|
| halves | r1, r2 (identical) | digital | 132 | 119 | 90.2 | 56 | 42.4 | 0 | 2 | 225 | 224 |
| halves | r1, r2 | scan | 132 | 108 | 81.8 | 19 | 14.4 | 0 | 45 | 1848 | 234 |
| halves | r1, r2 | **all** | 264 | **227** | **86.0** | 75 | **28.4** | **0** | 47 | 265 | **233** |
| no halves | r1, r2 (identical) | digital | 132 | 119 | 90.2 | 53 | 40.2 | 0 | 1 | 111 | 112 |
| no halves | r1, r2 | scan | 132 | 106 | 80.3 | 20 | 15.2 | 0 | 46 | 877 | 113 |
| no halves | r1, r2 | **all** | 264 | **225** | **85.2** | 73 | **27.7** | **0** | 47 | 141 | **113** |

\* A value with no fuzzy match in page 1's text layer or whole-page Tesseract OCR (`score_real.HALLUCINATION_FUZZY`). On scans
Tesseract's own misreads make right values miss, so this is an upper bound there, not a hallucination count; on digital pages it is
meaningful. The scanned documents are multi-page, hence s/doc much larger than s/page.

**Engine failures.** No page-1 engine failure (no reply, or an unparseable one) in any of the 32 document runs; the GLM parser
fix holds, including the document that failed before. Every document completed. (The failure count covers page 1 only.)

**Per field.** Summed over both repeats (out of 8), right/auto/wrong@auto. Fields where the two configurations differ:

| field | halves digital | halves scan | no halves digital | no halves scan |
|---|---|---|---|---|
| accounting_information | 8/6/0 | 4/2/0 | 6/4/0 | 6/2/0 |
| agent_iata_code | 8/8/0 | 6/0/0 | 8/8/0 | 2/0/0 |
| airport_of_departure | 4/4/0 | 6/0/0 | 8/4/0 | 2/0/0 |
| airport_of_destination | 8/2/0 | 8/0/0 | 8/0/0 | 8/0/0 |
| consignee_address | 6/0/0 | 6/0/0 | 8/0/0 | 6/0/0 |
| currency | 8/6/0 | 8/0/0 | 8/6/0 | 6/0/0 |
| declared_value_carriage | 8/4/0 | 8/0/0 | 6/4/0 | 6/0/0 |
| declared_value_customs | 8/6/0 | 8/0/0 | 6/4/0 | 8/0/0 |
| destination_code | 2/0/0 | 4/0/0 | 4/0/0 | 4/0/0 |
| flight_date | 8/4/0 | 6/0/0 | 6/4/0 | 6/0/0 |
| hs_code | 6/4/0 | 2/2/0 | 6/4/0 | 6/4/0 |
| rate_class | 4/0/0 | 4/0/0 | 6/2/0 | 6/0/0 |
| shipper_name | 8/6/0 | 8/0/0 | 6/4/0 | 8/0/0 |

Wrong at auto is 0 in every cell of both configurations.

**Reading it.** The two repeats of each configuration gave identical counts, so the difference is not run-to-run noise, but it is
2 fields of 264 on 8 documents (one more or one fewer right value on a couple of documents), with fields moving in both directions.
Halves costs 2.1x the GPU time per page.

**Recommendation:** turn half-page reads off for the pilot. Same safety (0 wrong at auto either way), -0.8 points of
fields right and -0.7 points of auto, within what 8 documents can resolve, for half the time per page. Revisit on a larger real set.

**Deviations from the app's shipped settings, for this run only:** `BATCH_JOB_TIMEOUT` 3600 s and engine `timeout_s` 600 s (T4s are
slower than the pilot GPU; with 120 s, slow pages would have timed out and been scored wrong for a reason unrelated to halves);
one Ollama server per GPU; the code was embedded in the private notebook because the repository is private. Timings are T4
timings, not pilot timings.
