# V14 switches and page routing: DEV results (January 2027)

V14 is the four-day accuracy sprint that added two switches to the reader: a candidate selector and a targeted reread. An *arm* is one full pass of the same documents with one set of switches. Aggregates only, from real DEV documents (8 AWBs, 34 pages; 4 digital, 4 scan). No value read from a document appears here. Every schema field of every document counts; a failed or missing field is wrong. Code: `hitansh/integration` (the reviewed PR stacks merged together; never merged to main). Runs on Kaggle, GPU T4 x2, two workers, page engines Qwen3-VL and GLM-OCR, half-page reads off.

## V14: candidate selector and targeted reread

One pass per arm on the same DEV snapshot, same code archive.

- **B**: the app default.
- **C_V14_SHADOW**: B plus the candidate selector and the targeted reread, both on.

The trace (`scripts/read_trace.py`) records every selector choice and reread per field, so the two switches are attributed separately inside one arm. Isolated "selector only" and "reread only" arms were not run: on 8 documents they would mostly show noise, at about 2 GPU hours.

| Arm / input | Right / fields | Auto / fields (%) | Wrong at auto | Review | False fills | Omissions | Page failures | Worker s/page | Wall |
|---|---|---|---|---|---|---|---|---|---|
| B, digital | 127 / 132 | 78 / 132 (59.1%) | 0 | 54 | 0 | 1 | | | |
| B, scan | 106 / 132 | 20 / 132 (15.2%) | 0 | 112 | 4 | 0 | | | |
| B, overall | 233 / 264 | 98 / 264 (37.1%) | 0 | 166 | 4 | 1 | 1 | 118.4 | ~53 min |
| C_V14_SHADOW, digital | 129 / 132 | 80 / 132 (60.6%) | 0 | 52 | 0 | 1 | | | |
| C_V14_SHADOW, scan | 108 / 132 | 19 / 132 (14.4%) | 0 | 113 | 4 | 0 | | | |
| C_V14_SHADOW, overall | 237 / 264 | 99 / 264 (37.5%) | 0 | 165 | 4 | 1 | 1 | 133.2 | ~59 min |

Notes on the columns:

- **Review** is fields not approved automatically.
- **False fills** (hallucinations) are values given where the label is blank; **omissions** are blanks where the label has a value. The other wrong fields are wrong text (spacing and punctuation, extra text, one-character and other differences).
- **Page failures** are counted apart from wrong fields. In both arms it is one failed reader call (`reader_calls_failed=1`).
- **Worker s/page** is summed worker seconds divided by 34 source pages.
- **Peak memory:** per-worker RSS peaked at 520.5 MiB (v14) and 567.9 MiB (B). Peak GPU memory was not sampled in this run. The Day 6 run, with the same readers and the reread off, peaked at 8.7 GB on GPU0 (Qwen3-VL) and 4.1 GB on GPU1 (GLM-OCR), of 15 GB each.

What the trace attributes to each switch:

| Switch | Fields changed | Wrong to right | Right to wrong | Added time | Calls |
|---|---|---|---|---|---|
| Candidate selector | 1 (digital) | 1 | 0 | none measurable | 0 extra reads |
| Targeted reread | 3 (digital) | 3 | 0 | 560.7 worker s (~140 s per digital document) | 36 (34 on reader disagreement, 2 on ungrounded values) |

- **Scans:** the reread made 0 calls, and the selector changed nothing. Its reasons were: no candidate supported 36, single candidate 93, no candidates 2, primary supported 1.
- **Approval:** no review was bypassed. Approval decisions are unchanged by both switches, by design (docs/approval-policy.md).
- **Fix counts are within the v14 arm, not between arms.** The trace compares each field before and after the switch inside the same pass. Between the two passes, digital rose only +2 although the switches fixed 4, so 2 other digital fields read worse in the v14 pass than in B. Scan rose +2 with no switch involved, and scan auto fell from 20 to 19. Both are run-to-run variation of the readers. On 8 documents, differences of ±2 fields are within noise.

### Recommendation per switch

The sprint's decision rule: recommend a candidate only with a healthy run, zero wrong at auto, positive net gains, no loss on digital or scan, no newly wrong critical field and no review bypass.

- **Candidate selector: recommend on.** It meets the rule: 0 wrong at auto, 1 fix, 0 regressions, no loss on either input, and no added time.
- **Targeted reread: recommend off.** It also meets the rule on accuracy (3 fixes, 0 regressions). But the 3 fixes are on fields that go to review either way, so they do not raise auto. At most they save the reviewer a correction. Meanwhile it adds 560.7 worker seconds (about 140 s per digital document, 14% of B's worker time). Revisit it once measured reviewer time per field is known (Day 7), to see whether pre-fixed review values save that time.
- **Limits:** both recommendations rest on 8 DEV documents. They need fresh DEV documents to confirm them. The sealed test set is not for choosing switches: it runs once, on the frozen configuration.

## Page routing (PAGE_ROUTING=shadow)

One cold pass with routing in shadow. Every page is still read, and the routing decisions are only recorded. They were scored against page roles labelled by a person from the images (`scripts/score_page_roles.py`).

- **Which pages are routed:** the app routes only packets of more than one page. The 5 one-page documents count as "not routed" and are always read.

| Human role \ router | awb | continuation | uncertain | not routed | skip proposed |
|---|---|---|---|---|---|
| awb (8) | 3 | 0 | 0 | 5 | 0 |
| continuation (6) | 0 | 5 | 1 | 0 | 0 |
| attachment (20) | 15 | 1 | 4 | 0 | 0 |

- **Safe:** no bill page would be skipped.
- **Saves nothing:** 0 of 20 attachment pages would be skipped. The 15 routed as awb carry the AWB form (house AWBs and similar), so the classifier sees an AWB.
- **Cost:** about 60 s of routing time across the three multi-page packets.
- **Recommendation: keep `PAGE_ROUTING=off`.** Skipping would need routing to tell a master AWB from a house AWB, which is a new feature, not a setting.

### Latency and memory from the same run

- **Per page:** a warm one-page document took about 2 min; the 13-page packet took 30 min.
- **Queueing:** one-page documents took 30–37 min from upload to result, almost all of it waiting behind the two large packets, because both workers were busy. Time in the queue, not reading time, was the main latency.
- **Cold vs warm:** on the same five one-page documents, cold averaged 135 s and warm 119 s.
- **Memory:** peak GPU memory was 8.7 GB (GPU0) and 4.1 GB (GPU1). Peak RAM for the whole machine was 21 GB, including the models and Postgres.
- **Failures:** no document failed.

## Findings for after the freeze

1. **One record per page.** The app writes one extraction record per page, so the 8 AWBs produced 34 records. Continuation and house-AWB pages each become their own AWB to review: 953 field review items, against 166 on the 8 master AWB pages (the pages a person labelled `awb`). Grouping a packet into one record per AWB is likely the largest cut in reviewer load available; it is untested.
2. **Queue priority for small documents.** A one-page AWB should not wait behind a 13-page packet. The options are to let small documents jump the queue, or to give them a worker of their own.

## Tests

- **Focused list:** the V14 focused pytest list passed on a disposable test database, plus `test_candidate_selector.py`, `test_crop_reread.py` and `test_read_trace.py`: 292 passed.
- **Full suite on integration:** 1578 passed, 45 skipped.
