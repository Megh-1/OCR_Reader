# Evaluation split and the fresh acceptance set

Fixed on 2026-12-28, before any acceptance document is collected. No document values here; documents are named by opaque ID only.

## The three pools

| Pool | What it is | What it may be used for |
|---|---|---|
| DEV | The 8 documents in `data/eval_real/dev/` (4 digital, 4 scan, 264 verified labels). The ACN template, the landmarks, the label rules and the reader choice were all made after seeing them. | Development and regression only. A DEV number is never reported as accuracy on new documents. |
| Old holdout | The 8 documents in `data/eval_real/test/`, split by `scripts/make_gold_split.py` (`SPLIT.json`). Its own `exposure_disclosed` list and the 2026-12-28 evidence audit record that four were used for vision-reader evaluation and error analysis and two others as adapter training pages. | Not independent. Keep it sealed (only `scripts/run_final_test.py` opens it) so the exposure does not grow, but never use it for an acceptance claim. |
| Fresh acceptance set | New verified client AWBs, collected after this date. | One locked acceptance run of a frozen release candidate (guide Day 9). Nothing else. |

## Rules for the fresh acceptance set

1. **Grouping before splitting.** Every copy of one bill (scan, re-scan, crop, photo, repeated copy inside a packet) is one group and lands in one pool. Duplicates are found privately by AWB number plus page hash; only the group ID leaves the protected store.
2. **No overlap with anything already used.** A group is excluded if its AWB number appears in DEV, the old holdout, the adapter training set (`scripts/make_train_set.py`) or any template-authoring sample. The check runs in protected storage and reports counts only.
3. **Template authoring uses separate samples.** A layout's template is drawn on a sample that is not in the acceptance set. A layout seen only in the acceptance set counts as "unseen layout".
4. **Frozen before it is opened.** Code commit, model digests, template versions, field definitions (client-approved), label revision and digest, and scoring rules are recorded in a run manifest first. The acceptance set is then opened once.
5. **Labels from people, not models.** Each field is read off the image by one person and checked by a second; an `absent`, `unreadable` or `outside the crop` status is recorded instead of a value where it applies. Labels are not changed after predictions are seen, except through a written adjudication kept with the run.
6. **Mix.** Digital PDFs, scans, photos, genuine crops, familiar and unseen layouts, blank cells, multiline text, poor contrast. Packets used for routing carry verified page roles (AWB, continuation, attachment).
7. **Size.** Zero errors among 299 independent automatic decisions are needed before the one-sided 95% upper bound on the wrong-at-auto rate drops below 1%. Fields of one bill fail together, so report per document and per layout as well.

## Open

Who collects and labels the set, and when, is tracked in `docs/run-questions.md` (Acceptance set).
