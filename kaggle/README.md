# Running Phase B on Kaggle

You upload `phase_b_kaggle.ipynb`. It contains everything it needs: it installs the programs, clones the repository at commit `1b390aa`, starts
the models, runs the benchmarks and packs the results into one zip. The other files in this folder are its sources.

## What you need first

**From Megh** (not in the repository, because they hold real data):

1. The folder `data/eval_real/dev`: the 8 development documents, `manifest.json` and `labels.csv`.
2. Optional, only for the Qwen2.5-VL LoRA comparison: `data/reader_profiles/waybill_B.json` and `waybill_M.json`, and the adapter folder
   `data/models/wb_v4_epoch3`.

**Do not upload `data/eval_real/test`.** The notebook refuses the held-out documents.

**Permission.** The waybills carry real names, addresses and phone numbers. Uploading them gives them to Kaggle, even in a private dataset. Whether
they may leave our machines is still an open question with the customer. Get a yes before step 3. Steps 1 and 2 use made-up pages and need no permission.

**Labels checked by a person.** `labels.csv` holds drafts, and none of its 264 rows has been checked. Do it on your own machine before step 3:

```
.venv\Scripts\python.exe kaggle\check_labels.py --dev data\eval_real\dev
```

then open http://127.0.0.1:8765. It shows each document's page 1 (click to zoom; the labels are page 1's) beside its 33 fields. Compare every value
with the page, correct a wrong one, leave a field that is blank on the page blank, tick it, and Save. It writes your initials into `verified_by`
for each ticked row and keeps a copy of the old file as `labels.csv.bak-<time>`; changing a value unticks it. There is deliberately no "tick all":
a row is checked only when someone looked at it. Never copy a model's answer into a label. Nothing leaves the machine (it listens on 127.0.0.1 and
loads nothing from the internet). Until every row has initials, every table says LABELS UNVERIFIED, and changing labels after a run means a new run.

**Photos.** The 8 documents are 4 scans and 4 digital PDFs, so as they are nothing measures how a photographed waybill is read. Print the
DIGITAL ones (08, 09, 10, 11), photograph each with a phone (whole page in frame, a few angles and lights, no flash glare), and add them:

```
.venv\Scripts\python.exe kaggle\phase_b_tools.py add-photos --dev data\eval_real\dev --photo 08=IMG_0001.jpg --photo 09=IMG_0002.jpg ...
```

(run it from the repository with `scripts\bench_page_engines.py` present: `git show gpu-benchmark:scripts/bench_page_engines.py > scripts\bench_page_engines.py`).
Each becomes `08p1`, `08p2`, ... of kind `photo`, straightened by the phone's orientation tag as the app does, with the source document's labels,
so check the labels BEFORE adding photos (a later save in `check_labels.py` copies the source's labels to its photos anyway). Photograph only
dev documents: a photo of a held-out waybill would put the test set into development, and the command refuses those ids. One photo of each of the four
(4 in all) fits one session and is enough to see a difference between scans and photos, not to measure photo accuracy precisely; the report says how many there were.

## Step 1: set up the notebook

1. Sign in to kaggle.com. In Settings, verify your phone number: GPU and internet access need it.
2. Create > New Notebook, then File > Import Notebook, and choose `phase_b_kaggle.ipynb`.
3. In the right-hand panel, under Session options: Accelerator **GPU T4 x2**, Internet **On**. Under Share, keep the notebook **Private**.

Kaggle changes its GPU types and weekly hours. Look at what your account offers; with one GPU the notebook still runs, with both models on that card.

## Step 2: smoke run (made-up pages)

1. Leave `MODE = "smoke"` in the first code cell and choose Run All.
2. The last cell must print `EVERY STAGE RAN`. If it prints `NOT COMPLETE`, read `/kaggle/working/phase_b_smoke/logs/<stage>.log`. Do not go on until it passes.

This proves the installation, both models, the full application and the reports. Its accuracy figures mean nothing.

## Step 3: upload the development set

1. Create > New Dataset. Upload the **contents** of the `dev` folder and set visibility to **Private**.

   ```
   manifest.json     [{"doc_id": "...", "file": "....pdf", "kind": "digital" | "scan" | "photo"}, ...]
   labels.csv        doc_id,field_id,value,verified_by   (33 rows for every document)
   the document files
   ```
2. Optional: a second Private dataset with the profiles and the adapter folder.
3. In the notebook: Add Input > Your Datasets > your dataset.

New documents can be added: one manifest entry, the file, and 33 label rows. Photos and skewed scans are what is missing most. Keep some
of the new ones out of this dataset for the held-out set, and never put two pictures of the same waybill on both sides.

## Step 4: full run

1. Set `MODE = "full"`. For the LoRA comparison also set `"crop_reader": True`; it is slow, so do it in a second session. The adapter has
   already seen 01 (read while it was chosen) and 02, 06, 12 (training pages), so any table over all 8 documents favours it. The report adds a
   table over the documents it has NOT seen (08, 09, 10, 11 and their photos; 08's form, with other values, was a base for its synthetic
   training data). That is 132 fields: enough to see a large difference, not a small one. The `page_engines_with_*` tables stay, marked by
   this note, for how the crop reader combines with the page engines, not for choosing the adapter.
2. Save Version > **Save & Run All (Commit)**, with the GPU selected in its advanced settings. It runs without the browser open.
3. The notebook prints its own estimate after loading the data, from the smoke run's timings on these T4s and the page count of every
   document (the full application reads all pages: 01 has 13, 02 and 06 have 8, so the 8 documents are 34 pages). For this set it says about
   6.6 hours of work plus about half an hour of setup. A photo reads as slowly as a scan and goes through every stage, so each adds about
   45 minutes: 4 photos come to about 9.5 hours (one session, just), 8 to about 12 (two sessions: attach the output and run again).
   The application stage cannot resume half-way, so it is skipped, not started, when the time left is shorter than its estimate.

The notebook stops starting new work after `HOURS = 10.5`, so that results are saved before the session limit. Work it did not reach is listed as not complete.

**To continue an unfinished run:** open the notebook, Add Input > Your Work > this notebook's output (only the latest one), and run it again with the
same data. Finished reads are kept. It refuses to mix results from different documents, labels, code or GPUs.

## Step 5: download

Open the finished version, go to Output, download `phase_b_full.zip`, and start with `SUMMARY.md`. Keep the zip private and out of git: it holds values
read from real waybills.

| Question | Where to look |
|---|---|
| Raw or preprocessed, for each reader | "Input experiments" (raw/raw, A, B, C) and "Each reader alone" |
| Primary and secondary reader | "Each reader alone", then "Ablation" |
| What agreement, grounding, rules and the template reader add | "Ablation" |
| Is the LoRA adapter worth keeping | ONLY "Crop readers: LoRA against base, on documents the adapter has NOT seen" in `report/app.md` |
| Image size, output limit, quantisation, parallel calls | "Optimisation sweep" |
| Speed, P95, failures, GPU memory | "Engines" and "Full application runs" |
| Why fields fail | "Failure analysis", and every case in `report/failures.csv` |

Judge on wrong values at `auto` first, then accuracy, then automatic coverage. A difference smaller than the spread between repeats is noise. With 8
documents (264 fields), even zero wrong automatic values only shows an error rate below about 1 in 88, so this cannot prove production accuracy.
The robustness table is synthetic damage, not accuracy.

## Step 6: choose, then test once

Choose the configuration from the development results and write it down with the reason. Only then run `scripts/run_final_test.py` on the held-out set, once.
This notebook does not do that, and it does not change the production configuration.

## What differs from production

In the Kaggle clone only: the job limit is 3600 s instead of 600, the engine timeout is 600 s instead of 120, and each GPU has its own Ollama server.
Calls that production's 120 s would have cut off are counted in the failure analysis.

## If something fails

| Message | What to do |
|---|---|
| no GPU found | Turn the accelerator on; check your weekly GPU quota |
| a download or `git clone` fails | Turn Internet on |
| expected one folder with manifest.json and labels.csv | Attach the dataset, or set `DATASET_DIR` to its folder |
| must have one row for each of the 33 fields | Add the rows it names; leave `value` empty if the page is blank there |
| come from another set-up | You changed data, labels or code: detach the earlier output |
| an engine is not healthy in `probe` | Read `logs/ollama_qwen.log` or `logs/ollama_glm.log` |

## Changing the notebook

Edit `notebook_cells.py`, `phase_b_tools.py` or `serve_crop_reader.py`, then run `python kaggle/build_notebook.py`. `scripts/bench_page_engines.py` comes
from the branch `gpu-benchmark`.
