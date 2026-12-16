# What a reviewer is shown for a value, and when values may be handled together

One rule set (`app/modules/evidence.py`) and one screen component (`frontend/src/components/FieldEvidence.jsx`) for Review "By field", "Same value",
"By document" and "One by one". It is display and review eligibility only: no tier, validation, grounding decision or score depends on it.

All boxes are fractions of the stored review image: the upright page, after any deskew or page flattening of the template path. What the page
engines were shown (raw or preprocessed) does not matter here, because they return text, not coordinates.

## Status of the evidence (`GET /results/{id}/locate`, and `entries[].evidence` in `GET /review/groups`)

| status | when | shown | may be handled in bulk |
|---|---|---|---|
| `template` | a template matched the page and the value was read from, or is not printed outside, the field's recorded box | crop of the box | yes |
| `located` | no template box; the source text is printed in exactly one place | crop around the words, with surroundings | yes |
| `ambiguous` | it could be in several places | whole page, every place marked, "Location uncertain" | no |
| `elsewhere` | a page engine's value found only outside the matched template's box | whole page, places marked, "Location uncertain" | no |
| `not_found` | not printed anywhere Tesseract can read it | whole page, "Location uncertain" | no |
| `blank` | nothing was read and there is no box | whole page, "Location uncertain" | no |
| `unavailable` | the page could not be searched | whole page, "Location uncertain" | no |
| `no_image` / `missing` | no stored page, or no such field | a message | no |

* **Template boxes** are recorded when the page is processed (`page_meta.field_boxes`), already moved by that page's alignment and registration shift.
  A page no template matched records none, and a template's default positions are never used instead. Results stored before this change have no
  recorded boxes: their values are located by text.
* **Located** means one place. A second run of words scoring within 5 points of the best one counts as another place.
* **Page words** are read with Tesseract once, when the page is processed (or at the first look, for older results), and kept in
  `extraction_results.page_words`, keyed by the image's MD5 and `WORDS_VERSION`.

## Bulk actions

"Accept all", "Accept N unchanged", "Accept N spot checks", "Correct all" and "accept agreed" take only values with reliable evidence. The server
enforces it (`422`, `evidence_<status>` per refused entry, nothing changed); the older rules (spot check, non-empty, not an audit sample) still apply.
"Accept agreed" leaves the others in the queue. A value without reliable evidence is resolved on its own.

In "Same value" the bulk buttons cover only the documents whose images are on screen, and are locked while any of them is uncertain.

## Limits

* Finding words depends on Tesseract. Handwriting, stamps and very poor scans will often be `not_found` even when a person can read them, so more of
  those values need individual review.
* A `template` crop shows where the form prints the field. It does not prove the value is there: the reviewer compares.
* Short values ("P", "1") are often printed in several places, so on a page without a template they are usually `ambiguous`.
