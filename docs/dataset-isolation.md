# Separating training, development and acceptance

Use `python scripts/split_guard.py` to inspect the existing split. This audit reads
only the two manifests and the frozen recipe. It emits counts and exits 1 for
known contamination or 2 for invalid input. An exit of 0 checks IDs only.
The audit cannot certify a corpus as independent.

## Findings on the legacy pool

The B/M crop recipe includes seven of eight DEV IDs. Neither recipe has a
direct ID collision with the older eight test IDs. However,
`scripts/make_gold_split.py` records prior visual evaluation of four test
documents and training of another adapter on two others. Retire the entire old
pool from acceptance and calibration. The recipe says which sources were
eligible. It cannot prove which crops a particular checkpoint consumed.

The corrected C benchmark used base page models and template evidence. The
local specialist adapter was absent. The team used DEV examples for template
authoring and reader selection, so the figures measure development performance.
A fresh independent sample is still necessary.

## Custodian workflow

1. Keep source files, labels, provenance, manifests and training exports inside
   approved private storage. Use isolated, access-controlled working storage on
   an encrypted volume. Keep any real results encrypted. Never put this data or
   its hashes in the repository. Use a disposable database and restricted logs.
2. Group shipment copies, rescans, packets, crops and augmentations **before**
   assigning partitions. Give each shipment an opaque random group key. Link
   derivatives to the SHA-256 digest of the original input. Use a separate
   authoring sample for every layout. Register prior exposure in the inventory,
   including retired examples, before admitting any new data.
3. In a fresh evaluation workspace, `scripts/build_eval_real.py` builds the
   legacy DEV pool and uses only new inputs under `data/new_real` for test.
   Existing evaluation manifests, labels, reservations and pins are protected.
   A new training recipe must remove DEV overlaps. Keep the historical recipe
   archived independently. The guard never edits assignments.
4. Review all 33 labels per test document, including blanks. Fill in
   `verified_by` on each row. The independent custodian prepares
   `data/eval_real/inventory.json`, a private array with one entry per artifact.
   Each entry has these required keys.

   | Key | Meaning |
   | --- | --- |
   | id | Opaque ASCII ID matching the manifest or training recipe |
   | role | train, template, dev, calibration, test or archive |
   | group | Common shipment key across digital, scan and packet variants |
   | sha256 | Lowercase SHA-256 of this artifact's bytes |
   | source_sha256 | Lowercase SHA-256 of its original source, same as sha256 for originals |

   Use letters, digits, hyphens and underscores in IDs and group keys. Start
   with a letter or digit. Archive entries cover historical sources outside
   active partitions. List each input once. Reserve legacy IDs 01 through 16.
   The training rows must cover exactly the B and M crop recipes in
   `data/real_awb/split.json`. A run without real training can use empty training lists.
5. Run `python scripts/split_guard.py --freeze` in the custodian environment.
   It checks the inventory, manifests, source documents in both evaluation
   splits and verified test grid. It creates `data/eval_real/lineage.json`
   exclusively. Review that file, then pin its SHA-256 as
   `IDP_LINEAGE_SHA256` in a separately controlled job configuration.
   Never derive the trusted pin automatically at job start. Freeze code, model
   versions, templates, field definitions and thresholds in the run manifest.
6. For real crop generation, provision the registry and both manifests with
   the training recipe. Keep test images and labels outside the training host.
   `scripts/make_train_set.py real_train` checks metadata and the bytes actually
   used. Existing unpinned real exports must be rebuilt. Pin the SHA-256 of
   each reviewed real JSONL export independently in `IDP_TRAIN_SHA256`
   (comma-separated). Supply both pins on the GPU box and ship
   `scripts/gpu/training_inputs.py` with the trainer. The loader checks crop
   bytes in either the folder or ZIP. Synthetic sets remain available without
   real-data pins. The loader rejects validation partitions.
7. For acceptance, the custodian places `LABELS_VERIFIED` only after review
   and runs `python scripts/run_final_test.py` in the isolated scoring
   environment with the approved pin. The runner verifies all test labels,
   reserves `SPENT` before starting inference, and emits aggregate results.
   A failed run remains spent. No raw final JSON or test OCR cache is written
   by these scripts. App storage and database retention still apply.

## Limits

Acceptance also refuses a test or calibration file, or a declared source,
whose bytes are anywhere in the legacy pool under `data/real_awb`, whatever
its name. A re-saved or rescanned copy still needs the inventory.

The guard detects exact content duplicates, declared ancestry and shared
groups. Different scans of a shipment need a shared group supplied by the
custodian. Omissions, incorrect annotations, a maliciously approved manifest,
unrecorded historical exposure and upstream pretraining cannot be ruled out.
The guard is a check on supported workflows. Enforce read permissions,
tenant isolation, access to the pin and write-once acceptance records outside
the repo. The local SPENT file alone cannot prevent a second run in a copy.

## DEV-only error diagnostics

Run `python -m scripts.dev_diagnostics <private-run-json>` inside the scoring
environment after inference. This reads the verified DEV grid and reports
field names, input types, mismatch patterns, approval state and counts. No
answers, filenames, document IDs or reviewer identities are exported. Incomplete
runs fail instead of shrinking the denominator. The scorer remains authoritative.
A reader mask is optional. Bits 1, 2 and 4 indicate raw primary, secondary and
template matches under the observation comparison. Null means unavailable.
An observed string pattern does not establish the root cause of an error.
