#!/usr/bin/env python
"""
Phase B helpers that scripts/bench_page_engines.py does not have. The Kaggle notebook writes this file into the clone's scripts/ folder and calls it there.

    make-smoke                        two MADE-UP documents, to prove the set-up works; never a result
    prepare-data --src DIR            copy the dev set in, build missing page images, check labels, duplicates and held-out ids
    probe --out FILE                  per engine: cold load time, GPU placement, one read, and how a failing server is reported
    template-run --name N --out FILE  the app WITHOUT the page engines: Tesseract templates, or a crop reader when READER_ENGINE is set
    app-report --app DIR --out DIR    accuracy, mean and P95 document latency of every full-app run
    sweep --engine E --name N ...     one changed setting, read over the dev set, saved in bench_page_engines' format
    sweep-report --sweeps DIR --reads DIR
    failures --reads DIR --out DIR    one row per wrong or blocked field, sorted into the brief's failure categories

Nothing here changes an app default: every variant lives in this process only.
"""

from __future__ import annotations

import argparse
import csv
import functools
import io
import json
import os
import statistics
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

from app import config  # noqa: E402
from app.modules import page_prep, page_reader  # noqa: E402
from app.modules.ingestion import extract_text_layers  # noqa: E402
from app.modules.vlm_reader.engines import EngineSpec, page_specs  # noqa: E402
from app.utils.compare import values_agree  # noqa: E402
from scripts import bench_page_engines as bench  # noqa: E402
from scripts.build_eval_real import TEST_IDS  # noqa: E402
from scripts.score_real import AWB_TEMPLATES  # noqa: E402

DEV = bench.DEV
PRODUCTION_TIMEOUT_S = 120  # config/reader_engines.json; calls above it would have failed in production
DUPLICATE_BITS = 6  # of 256: page images this close are shown to a person as possible duplicates


# ----- data -----------------------------------------------------------------------------------------------------------------------------------------------

# Invented values. The AWB number passes the mod-7 check and weight x rate = total, so the rule gates have something to accept.
SMOKE = {
    "awb_number": "999-12345675", "carrier": "EXAMPLE AIRWAYS", "shipper_name": "SAMPLE SHIPPER LTD", "shipper_address": "1 TEST ROAD SAMPLETOWN",
    "consignee_name": "SAMPLE CONSIGNEE LLC", "consignee_address": "2 DEMO STREET EXAMPLE CITY", "agent_name": "PLACEHOLDER CARGO SAMPLETOWN", "agent_iata_code": "12-3/4567",
    "airport_of_departure": "MUMBAI", "airport_of_destination": "DUBAI", "destination_code": "DXB", "first_carrier_code": "XX", "flight_date": "XX1234/05MAR", "currency": "INR",
    "charges_code": "PP", "declared_value_carriage": "NVD", "declared_value_customs": "NCV", "accounting_information": "FREIGHT PREPAID", "pieces_rcp": "12",
    "gross_weight": "240.5", "rate_class": "Q", "chargeable_weight": "250.0", "rate_charge": "100.00", "total_charge": "25000.00", "nature_of_goods": "COTTON SHIRTS",
    "hs_code": "", "invoice_reference": "", "prepaid_weight_charge": "25000.00", "total_other_charges_agent": "500.00", "total_other_charges_carrier": "750.00",
    "total_prepaid": "26250.00", "executed_date": "05-MAR-2026", "executed_place": "MUMBAI",
}


def make_smoke(_args: argparse.Namespace) -> int:
    if set(SMOKE) != set(page_reader.FIELD_IDS):
        raise SystemExit("the made-up document does not have the app's 33 fields")
    if (DEV / "manifest.json").exists():
        raise SystemExit(f"{DEV} already holds a dataset; the smoke set is only for an empty clone")
    DEV.mkdir(parents=True, exist_ok=True)
    pdf = fitz.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_text((330, 34), "Not Negotiable Air Waybill", fontsize=11)
    page.insert_text((40, 34), "MADE-UP TEST PAGE", fontsize=8)
    for i, (fid, label, _d) in enumerate(page_reader.FIELD_DEFS):
        x, y = 40 + 270 * (i % 2), 50 + 42 * (i // 2)
        page.draw_rect(fitz.Rect(x, y, x + 262, y + 38), width=0.6)
        page.insert_text((x + 4, y + 11), label, fontsize=7)
        page.insert_text((x + 8, y + 29), SMOKE[fid], fontsize=11)
    png = page.get_pixmap(dpi=200).tobytes("png")
    (DEV / "smoke_digital.pdf").write_bytes(pdf.tobytes(no_new_id=True))
    (DEV / "smoke_digital.png").write_bytes(png)
    rng = np.random.default_rng(0)
    gray = np.array(Image.open(io.BytesIO(png)).convert("L"), dtype=np.int16)
    Image.fromarray(np.clip(gray + rng.normal(0, 6, gray.shape), 0, 255).astype(np.uint8)).save(DEV / "smoke_scan.png", dpi=(200, 200))
    entries = [{"doc_id": "smoke_digital", "file": "smoke_digital.pdf", "kind": "digital"}, {"doc_id": "smoke_scan", "file": "smoke_scan.png", "kind": "scan"}]
    (DEV / "manifest.json").write_text(json.dumps(entries, indent=1), encoding="utf-8")
    with (DEV / "labels.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["doc_id", "field_id", "value", "verified_by"])
        w.writerows([e["doc_id"], fid, SMOKE[fid], ""] for e in entries for fid in page_reader.FIELD_IDS)
    print("SMOKE SET WRITTEN: two made-up pages. Nothing measured on them is a result.")
    return 0


# Which dev documents the custom LoRA adapter has already seen (CLAUDE.md, "Rules that must stay in the experiment"): a comparison on them favours it.
ADAPTER_SEEN = {"01": "read while the adapter was chosen", "02": "training page", "06": "training page", "12": "training page"}
PHOTO_TAG = "p"  # a photo of dev document 08 is 08p1, 08p2, ...


def _source_of(doc_id: str) -> str:
    """The document a photo was taken of (08p1 -> 08); any other id is its own source."""
    head, tag, n = doc_id.rpartition(PHOTO_TAG)
    return head if tag and head and n.isdigit() else doc_id


def add_photos(args: argparse.Namespace) -> int:
    """Adds phone photos of dev documents to a dev folder: the image (straightened by its EXIF tag), a manifest entry of kind photo and a copy of the
    source document's 33 label rows. A photo shows the same document, so its labels are the source's, including who checked them."""
    d: Path = args.dev
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    ids = {m["doc_id"] for m in manifest}
    with (d / "labels.csv").open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        columns, rows = reader.fieldnames, list(reader)
    added = []
    for item in args.photo:
        source, _, file = item.partition("=")
        path = Path(file)
        if source in TEST_IDS:
            raise SystemExit(f"refused: {source} belongs to the held-out test set")
        if source not in ids or _source_of(source) != source:
            raise SystemExit(f"{source} is not a document of {d / 'manifest.json'} (give the id of the document that was photographed, e.g. 08)")
        if not path.is_file():
            raise SystemExit(f"no such file: {path}")
        n = 1
        while f"{source}{PHOTO_TAG}{n}" in ids:
            n += 1
        doc_id = f"{source}{PHOTO_TAG}{n}"
        img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        img.save(d / f"{doc_id}.jpg", quality=95)  # the photo itself, upright; the app reads it like any uploaded JPEG
        img.save(d / f"{doc_id}.png")
        manifest.append({"doc_id": doc_id, "file": f"{doc_id}.jpg", "kind": "photo"})
        rows += [{**r, "doc_id": doc_id} for r in rows if r["doc_id"] == source]
        ids.add(doc_id)
        added.append(f"{doc_id} ({img.width}x{img.height}, from {path.name})")
    (d / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    with (d / "labels.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)
    print("added:", *added, sep="\n  ")
    return 0


def _right_on(run: dict, labels: dict[str, dict[str, str]], ids: list[str]) -> tuple[int, int]:
    """Fields right on the given documents, scored as score_real.score does (a failed or refused document counts wrong)."""
    right = fields = 0
    for doc_id in ids:
        res = run.get("docs", {}).get(doc_id)
        usable = bool(res) and res.get("status") == "ok" and res.get("template_id") in AWB_TEMPLATES
        for fid, want in labels[doc_id].items():
            fields += 1
            f = (res or {}).get("fields", {}).get(fid) if usable else None
            right += f is not None and values_agree(fid, f.get("value") or "", want)
    return right, fields


def _page_hash(path: Path) -> np.ndarray:
    small = np.array(Image.open(path).convert("L").resize((17, 16), Image.Resampling.LANCZOS), dtype=np.int16)
    return (small[:, 1:] > small[:, :-1]).ravel()


def prepare_data(args: argparse.Namespace) -> int:
    src: Path = args.src
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    ids = [m["doc_id"] for m in manifest]
    if held_out := sorted(set(ids) & set(TEST_IDS)):
        raise SystemExit(f"refused: {held_out} belong to the held-out test set. Upload only the dev folder.")
    if len(ids) != len(set(ids)):
        raise SystemExit("the manifest repeats a doc_id")
    DEV.mkdir(parents=True, exist_ok=True)
    for m in manifest:
        if Path(m["file"]).name != m["file"] or m["kind"] not in ("digital", "scan", "photo"):
            raise SystemExit(f"manifest entry {m['doc_id']}: 'file' must be a plain file name and 'kind' one of digital, scan, photo")
        if not (src / m["file"]).exists():
            raise SystemExit(f"{m['file']} is in the manifest but not in the dataset")
        (DEV / m["file"]).write_bytes((src / m["file"]).read_bytes())
        png = DEV / f"{m['doc_id']}.png"
        if (src / png.name).exists():
            png.write_bytes((src / png.name).read_bytes())
        elif m["file"].lower().endswith(".pdf"):
            with fitz.open(DEV / m["file"]) as pdf:
                png.write_bytes(pdf[0].get_pixmap(dpi=200).tobytes("png"))
        else:
            ImageOps.exif_transpose(Image.open(DEV / m["file"])).convert("RGB").save(png)  # a phone's rotation tag, as ingestion applies it
    (DEV / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    (DEV / "labels.csv").write_bytes((src / "labels.csv").read_bytes())

    with (DEV / "labels.csv").open(newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r["doc_id"] in set(ids)]
    have: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        have[r["doc_id"]].add(r["field_id"])
    for d in ids:  # a field with no row would silently leave the denominator; a field that IS blank on the page has a row with an empty value
        if have[d] != set(page_reader.FIELD_IDS):
            raise SystemExit(f"document {d}: labels.csv must have one row for each of the 33 fields; missing {sorted(set(page_reader.FIELD_IDS) - have[d])}, "
                             f"unknown {sorted(have[d] - set(page_reader.FIELD_IDS))}")
    verified = sum(bool((r.get("verified_by") or "").strip()) for r in rows)
    print(f"{len(ids)} documents: {dict(Counter(m['kind'] for m in manifest))}; {len(rows)} labels, {sum(not r['value'].strip() for r in rows)} of them blank on the page")
    print(f"labels checked by a person: {verified}/{len(rows)}" + ("" if verified == len(rows) else "  -> every accuracy figure will be marked LABELS UNVERIFIED"))
    if not any(m["kind"] == "photo" for m in manifest):
        print("no photos in this set: nothing here can say how photographed waybills are read")
    hashes = {d: _page_hash(DEV / f"{d}.png") for d in ids}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if _source_of(a) == _source_of(b):
                continue  # a photo of a document is meant to look like it
            if int((hashes[a] != hashes[b]).sum()) <= DUPLICATE_BITS:
                print(f"possible duplicate pages, look at them: {a} and {b}")
    return 0


# ----- engines -------------------------------------------------------------------------------------------------------------------------------------------


def _ollama(spec: EngineSpec, path: str, body: dict | None = None, timeout: float = 900) -> dict:
    url = spec.url.rstrip("/").removesuffix("/v1") + path
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=timeout) as r:
        return json.loads(r.read())


def probe(args: argparse.Namespace) -> int:
    manifest = json.loads((DEV / "manifest.json").read_text(encoding="utf-8"))
    one_per_kind = list({m["kind"]: m for m in reversed(manifest)}.values())
    out: dict[str, dict] = {}
    healthy = True
    config.READER_VLM_INPUT = "raw"
    for spec in page_specs():
        _ollama(spec, "/api/generate", {"model": spec.model, "keep_alive": 0})
        time.sleep(5)
        t0 = time.time()
        _ollama(spec, "/api/generate", {"model": spec.model, "keep_alive": -1})
        load_s = time.time() - t0
        running = [{k: m.get(k) for k in ("name", "digest", "size", "size_vram", "context_length")} for m in _ollama(spec, "/api/ps")["models"]]
        reads = {}
        for m in one_per_kind:
            r = bench.read_document(spec, m, "raw")
            reads[m["doc_id"]] = {k: r[k] for k in ("status", "reason", "seconds", "image_size", "calls")} | {"fields_filled": sum(bool(f["value"]) for f in r["fields"].values())}
        # A server that is slow or does not know the model must give a failed read, never an exception or an invented value.
        slow = bench.read_document(spec.model_copy(update={"timeout_s": 0.5}), one_per_kind[0], "raw")
        missing = bench.read_document(spec.model_copy(update={"model": "no-such-model"}), one_per_kind[0], "raw")
        handled = all(r["status"] == "failed" and not r["fields"] for r in (slow, missing))
        on_gpu = bool(running) and all(m["size"] and m["size_vram"] == m["size"] for m in running)
        ok = handled and all(r["status"] == "ok" and r["fields_filled"] for r in reads.values())
        healthy &= ok
        out[spec.name] = {"model": spec.model, "cold_load_s": round(load_s, 1), "running": running, "fully_on_gpu": on_gpu, "reads": reads, "failures_handled": handled, "ok": ok}
        print(f"{spec.name} ({spec.model}): loaded in {load_s:.0f} s, fully on GPU: {on_gpu}, failures handled: {handled}")
        for d, r in reads.items():
            print(f"   {d}: {r['status']}, {r['fields_filled']}/33 fields filled, {r['seconds']} s, {len(r['calls'])} call(s)")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0 if healthy else 1


def sweep(args: argparse.Namespace) -> int:
    path = args.out_dir / f"{args.name}.json"
    if path.exists():
        print(f"{path.name}: already there, kept")
        return 0
    spec = next((s for s in page_specs() if s.name == args.engine), None)
    if spec is None:
        raise SystemExit(f"{args.engine} is not a page engine in {config.READER_ENGINES_FILE}")
    updates = {k: v for k, v in (("model", args.model), ("max_tokens", args.max_tokens)) if v}
    spec = spec.model_copy(update=updates)
    config.READER_VLM_INPUT = "raw"
    for name in ("halves", "sharper", "layer"):
        if getattr(args, name) is not None:
            setattr(config, f"READER_PAGE_{name.upper()}", bool(getattr(args, name)))
    if args.long_edge:
        original = page_reader.read_page

        @functools.wraps(original)
        def read_page(png, spec, **kw):  # the half-page calls of read_page pass their own size and keep it
            kw.setdefault("max_long_edge", args.long_edge)
            return original(png, spec, **kw)

        page_reader.read_page = read_page
    manifest = json.loads((DEV / "manifest.json").read_text(encoding="utf-8"))
    bench.read_document(spec, manifest[0], "raw")  # warm-up, discarded
    with bench.VramWatch(args.vram_cmd) as vram, ThreadPoolExecutor(args.workers) as pool:
        t0 = time.time()
        docs = dict(zip([m["doc_id"] for m in manifest], pool.map(lambda m: bench.read_document(spec, m, "raw"), manifest), strict=True))
        wall = time.time() - t0
    settings = {k: getattr(args, k) for k in ("long_edge", "halves", "sharper", "layer", "model", "max_tokens", "workers")}
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"engine": args.engine, "mode": "raw", "repeat": 1, "workers": args.workers, "wall_s": round(wall, 1), "vram_peak_mib": vram.peak, "name": args.name,
                                "settings": settings, "spec": spec.model_dump(), "served_models": bench.served_models(spec), "docs": docs}, indent=1), encoding="utf-8")
    print(f"{args.name}: {sum(d['status'] == 'ok' for d in docs.values())}/{len(docs)} documents in {wall:.0f} s")
    return 0


def _runs(folder: Path, pattern: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob(pattern))]


def _title(verified: bool) -> list[str]:
    return [] if verified else ["**LABELS UNVERIFIED: every accuracy figure below is provisional.**", ""]


def sweep_report(args: argparse.Namespace) -> int:
    manifest, labels, verified = bench.load_split("dev")
    pages = {m["doc_id"]: bench._page_text("dev", m) for m in manifest}
    lines = ["# Optimisation sweep (DEV, raw input, one reader at a time)", "", *_title(verified),
             "One setting is changed per row. Each variant was read once, so a difference smaller than the default's own spread between repeats is noise.", ""]
    rows = []
    for engine in sorted({r["engine"] for r in _runs(args.sweeps, "*.json") if "docs" in r}):
        lines += [f"## {engine}", "", "| setting | right | reads failed | truncated | mean s | p95 s | documents/min | workers | prompt tokens per call | peak GPU memory, MiB |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        defaults = _runs(args.reads, f"{engine}__raw__r*.json")
        for name, runs in [("default", defaults), *((r["name"], [r]) for r in _runs(args.sweeps, "*.json") if r.get("engine") == engine)]:
            if not runs:
                continue
            totals = [Counter(bench.measure(bench.combine({engine: r}, bench.GATES, manifest, pages), manifest, labels, pages)["totals"]) for r in runs]
            e = bench.engine_row(runs)
            tokens = [c["usage"]["prompt_tokens"] for r in runs for d in r["docs"].values() for c in d["calls"] if (c.get("usage") or {}).get("prompt_tokens")]
            right = bench.span([t["right"] for t in totals])
            rows.append({"engine": engine, "name": name, "settings": runs[0].get("settings"), "right": [t["right"] for t in totals], "fields": totals[0]["fields"], **e})
            lines.append(f"| {name} | {right}/{totals[0]['fields']} | {e['failed_reads']}/{e['reads']} | {e['truncated_replies']} | {e['mean_s']} | {e['p95_s']} | {e['docs_per_min']} | "
                         f"{','.join(map(str, e['workers']))} | {round(sum(tokens) / len(tokens)) if tokens else '-'} | {e['vram_peak_mib'] or 'not measured'} |")
        lines.append("")
    (args.sweeps / "report").mkdir(parents=True, exist_ok=True)
    (args.sweeps / "report" / "sweep.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    (args.sweeps / "report" / "sweep.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


# ----- the full app --------------------------------------------------------------------------------------------------------------------------------------------


def template_run(args: argparse.Namespace) -> int:
    """The dev set through the app's own API and workers in template mode. With READER_ENGINE set, the pages of a matched template go to that crop reader."""
    from scripts import bench_vlm_input as app_bench

    if args.out.exists():
        print(f"{args.out.name}: already there, kept")
        return 0
    if problems := app_bench.check_dataset("dev") + app_bench.check_database(config.DATABASE_URL)[0] + app_bench.check_redis(config.REDIS_URL):
        raise SystemExit("\n".join(problems))
    os.environ["READER_MODE"] = "template"  # run_mode hands this process's environment to the API and the workers it starts
    app_bench.check_mode = lambda *_a: None  # it checks which image the PAGE engines were shown; none is used here
    manifest = json.loads((DEV / "manifest.json").read_text(encoding="utf-8"))
    run = app_bench.run_mode("raw", [DEV / m["file"] for m in manifest], args.slot, args.workers, False, args.timeout_min * 60)
    readers = Counter(d.get("reader") or d.get("status", "?") for d in run["docs"].values())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    used = not args.expect_reader or readers[args.expect_reader] > 0
    out = args.out if used else args.out.with_suffix(".not_used.json")
    out.write_text(json.dumps({**run, "mode": args.name, "repeat": 1, "readers": readers}, indent=1), encoding="utf-8")
    print(f"{args.name}: {len(run['docs'])} documents in {run['batch_seconds']} s, read by {dict(readers)}")
    if not used:
        print(f"no page was read by {args.expect_reader!r}: this run does not measure that reader, so it is kept apart as {out.name}")
    return 0 if used else 1


def app_report(args: argparse.Namespace) -> int:
    _manifest, _labels, verified = bench.load_split("dev")
    lines = ["# Full application runs (DEV)", "", *_title(verified),
             "Seconds are per document inside a worker, all its pages included. Documents that failed or were refused stay in every denominator.", "",
             "| run | repeat | right | auto | wrong at auto | documents completed | an engine was down | mean s | p95 s | documents/min | read by |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    rows = []
    for path in sorted(args.app.glob("*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        if "batch_seconds" not in run or path.name.startswith("robustness") or ".not_used" in path.name:
            continue
        t: Counter = Counter()
        for kind in bench.score(run, "dev")["by_kind"].values():
            t.update(kind)
        docs = run["docs"].values()
        seconds = [d["seconds"] for d in docs if d.get("seconds") is not None]
        done = sum(d.get("status") == "ok" for d in docs)
        readers = Counter(d.get("reader") or d.get("status", "?") for d in docs)
        row = {
            "run": run["mode"], "repeat": run["repeat"], **{k: t[k] for k in ("right", "auto", "wrong_auto", "fields")}, "completed": done, "documents": len(docs),
            "engine_down": sum(bool(d.get("engines_down")) for d in docs), "mean_s": round(statistics.mean(seconds), 1) if seconds else None,
            "p95_s": round(bench.p95(seconds), 1) if seconds else None, "docs_per_min": round(60 * done / run["batch_seconds"], 2) if run["batch_seconds"] else None, "readers": dict(readers),
        }
        rows.append(row)
        lines.append(f"| {row['run']} | {row['repeat']} | {row['right']}/{row['fields']} | {row['auto']}/{row['fields']} | {row['wrong_auto']} | {done}/{row['documents']} | "
                     f"{row['engine_down']} | {row['mean_s']} | {row['p95_s']} | {row['docs_per_min']} | {', '.join(f'{k} {n}' for k, n in readers.items())} |")
    manifest, labels, _ = bench.load_split("dev")
    unseen = [m["doc_id"] for m in manifest if _source_of(m["doc_id"]) not in ADAPTER_SEEN]
    seen = [m["doc_id"] for m in manifest if _source_of(m["doc_id"]) in ADAPTER_SEEN]
    runs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.app.glob("*.json")) if p.stem in ("template", "qwen25vl_base", "qwen25vl_lora")}
    if "qwen25vl_lora" in runs:
        lines += ["", "## Crop readers: LoRA against base, on documents the adapter has NOT seen", "",
                  (f"Only this table may compare the adapter with the base model. It has seen {', '.join(f'{k} ({v})' for k, v in ADAPTER_SEEN.items())}; "
                  "photos of those count as seen. 08 was a base for the synthetic training waybills (its form, with other values). "
                  f"{len(unseen)} documents, {33 * len(unseen)} fields: a difference of a few fields is not a result."), "",
                  "| reader | right, never seen | right, seen (biased, for reference only) |", "|---|---|---|"]
        for name, run in runs.items():
            (a, n), (b, m) = _right_on(run, labels, unseen), _right_on(run, labels, seen)
            lines.append(f"| {name} | {a}/{n} | {b}/{m} |")
            rows.append({"run": name, "right_unseen": a, "fields_unseen": n, "right_seen": b, "fields_seen": m})
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "app.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    (args.out / "app.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


# ----- failure analysis ----------------------------------------------------------------------------------------------------------------------------------

# bench_page_engines.failure_kind sorts mechanically; these are the brief's names for the same thing.
CATEGORY = {"missed (read as blank)": "missing value", "another field's value": "wrong field association", "other text of the page": "wrong field association",
            "not on the page": "hallucination", "cut short or too long": "OCR recognition", "misread characters": "OCR recognition", "no engine answered": "engine failure"}


def _category(fid: str, got: str, source: str, want: str, labels: dict[str, str], page) -> tuple[str, str]:
    kind = bench.failure_kind(fid, got, want, labels, page)
    if got and want and source and values_agree(fid, source, want):
        return kind, "incorrect normalisation"  # the model copied the right text and the value made from it is wrong
    if kind == "filled a blank field":
        return kind, "wrong field association" if page.best_score(got) >= bench.HALLUCINATION_FUZZY else "hallucination"
    return kind, CATEGORY[kind]


def _blocked_by(reasons: list[str]) -> str:
    """Why a value did not reach auto, in the brief's words; a failed rule is named first because it alone sends the field to review."""
    if set(reasons) - bench.TIER_REASONS:
        return "validation failure"
    for reason, name in (("readers_disagree", "reader disagreement"), ("not_grounded", "grounding failure")):
        if reason in reasons:
            return name
    return "no second reading" if {"single_reader", "no_second_reader_value"} & set(reasons) else "blank"


def failures(args: argparse.Namespace) -> int:
    manifest, labels, verified = bench.load_split("dev")
    pages = {m["doc_id"]: bench._page_text("dev", m) for m in manifest}
    flags: dict[str, list[str]] = {}
    for m in manifest:
        path = DEV / m["file"]
        layers = extract_text_layers(path.read_bytes()) if path.suffix.lower() == ".pdf" else []
        flags[m["doc_id"]] = page_prep.prepare_page((DEV / f"{m['doc_id']}.png").read_bytes(), layers[0] if layers else None).quality.get("flags", [])
    extras = {}
    for item in args.extra:
        name, _, file = item.partition("=")
        extras[name] = json.loads(Path(file).read_text(encoding="utf-8"))
    primary, *seconds = args.engines.split(",")
    rows: list[dict] = []
    groups: dict[tuple[str, str, str], Counter] = defaultdict(Counter)
    slow = {"calls": 0, "over_production_timeout": 0}
    for mode in bench.MODES:
        per_engine = {e: _runs(args.reads, f"{e}__{mode}__r*.json") for e in (primary, *seconds)}
        for runs in per_engine.values():
            calls = [c for r in runs for d in r["docs"].values() for c in d["calls"]]
            slow["calls"] += len(calls)
            slow["over_production_timeout"] += sum(c["seconds"] > PRODUCTION_TIMEOUT_S for c in calls)
        for i in range(min(len(r) for r in per_engine.values())):
            alone = {e: {e: r[i]} for e, r in per_engine.items()}
            together = {e: r[i] for e, r in per_engine.items()}
            for config_name, readers in [*alone.items(), ("both page engines", together), *([("with " + " + ".join(extras), {**together, **extras})] if extras else [])]:
                result = bench.combine(readers, bench.GATES, manifest, pages)
                for m in manifest:
                    doc_id, want_all = m["doc_id"], labels[m["doc_id"]]
                    doc = result["docs"][doc_id]
                    for fid, want in want_all.items():
                        f = doc.get("fields", {}).get(fid)
                        right = f is not None and values_agree(fid, f["value"], want)
                        auto = f is not None and f["tier"] == "auto"
                        for group in [f"kind: {m['kind']}", *(f"quality flag: {x}" for x in flags[doc_id] or ["none"])]:
                            groups[config_name, mode, group].update(fields=1, right=int(right), auto=int(auto), wrong_auto=int(auto and not right))
                        if right and auto:
                            continue
                        source = "" if f is None else next((r["docs"][doc_id]["fields"].get(fid, {}).get("source_text") or "" for n, r in readers.items() if n == doc["primary"]), "")
                        kind, category = ("", "right, but not approved") if right else ("no engine answered", "engine failure") if f is None else _category(
                            fid, f["value"], source, want, want_all, pages[doc_id])
                        rows.append({
                            "configuration": config_name, "input": mode, "repeat": i + 1, "doc_id": doc_id, "kind": m["kind"], "quality_flags": " ".join(flags[doc_id]), "field": fid,
                            "label": want, "value": "" if f is None else f["value"], "source_text": source, "right": right, "tier": "" if f is None else f["tier"],
                            "category": category, "detail": kind, "not_auto_because": "" if f is None or auto else _blocked_by(f["reasons"]),
                            "reasons": "" if f is None else " ".join(f["reasons"]),
                            "other_readers": "" if f is None else json.dumps({n: r["docs"].get(doc_id, {}).get("fields", {}).get(fid, {}).get("value", "") for n, r in readers.items() if n != doc["primary"]}, ensure_ascii=False),
                        })
    args.out.mkdir(parents=True, exist_ok=True)
    if not rows:
        raise SystemExit("no reads found to analyse")
    with (args.out / "failures.csv").open("w", newline="", encoding="utf-8-sig") as fh:  # the BOM makes Excel read it as UTF-8
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    configs = list(dict.fromkeys((r["configuration"], r["input"]) for r in rows))
    head = "| | " + " | ".join(f"{c}, {m}" for c, m in configs) + " |"
    rule = "|---|" + "---|" * len(configs)

    def table(title: str, key: str, chosen: list[dict]) -> list[str]:
        counts = Counter((r[key], r["configuration"], r["input"]) for r in chosen)
        names = sorted({r[key] for r in chosen})
        return [f"## {title}", "", head, rule, *(f"| {n} | " + " | ".join(str(counts[n, c, m]) for c, m in configs) + " |" for n in names), ""]

    wrong = [r for r in rows if not r["right"]]
    lines = ["# Failure analysis (DEV)", "", *_title(verified), "Counts are summed over repeats. The categories are assigned by rule, to sort the rows of failures.csv for a person; they do not explain a failure.", "",
             f"Calls longer than the production timeout of {PRODUCTION_TIMEOUT_S} s: {slow['over_production_timeout']} of {slow['calls']}. This run allowed longer; production would have retried or failed them.", "",
             *table("Wrong fields by category", "category", wrong), *table("Why a field was not approved automatically (right and wrong values)", "not_auto_because", [r for r in rows if r["not_auto_because"]]),
             *table("Wrong fields by document", "doc_id", wrong)]
    lines += ["## Accuracy by input kind and image quality", "", "Quality flags are the app's own advisory measurements. The same document counts once under each of its flags.", "",
              "| configuration | input | group | right | auto | wrong at auto |", "|---|---|---|---|---|---|"]
    lines += [f"| {c} | {m} | {g} | {n['right']}/{n['fields']} | {n['auto']}/{n['fields']} | {n['wrong_auto']} |" for (c, m, g), n in sorted(groups.items())]
    lines += ["", "## Wrong values that were approved automatically (all of them)", "", "| configuration | input | repeat | document | field | label | value | category |", "|---|---|---|---|---|---|---|---|"]
    cell = lambda s: str(s).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    lines += [f"| {r['configuration']} | {r['input']} | {r['repeat']} | {r['doc_id']} | {r['field']} | {cell(r['label'])} | {cell(r['value'])} | {r['category']} |" for r in wrong if r["tier"] == "auto"] or ["| none | | | | | | | |"]
    lines += ["", "## Examples (first three of each category, both page engines, raw, first repeat)", "", "| category | document | field | label | value | detail |", "|---|---|---|---|---|---|"]
    seen: Counter = Counter()
    for r in wrong:
        if (r["configuration"], r["input"], r["repeat"]) == ("both page engines", "raw", 1) and seen[r["category"]] < 3:
            seen[r["category"]] += 1
            lines.append(f"| {r['category']} | {r['doc_id']} | {r['field']} | {cell(r['label'])} | {cell(r['value'])} | {r['detail']} |")
    (args.out / "failures.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[: lines.index("## Accuracy by input kind and image quality")]))
    print(f"{len(wrong)} wrong fields and {len(rows) - len(wrong)} right-but-not-approved fields -> {args.out / 'failures.csv'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True)
    sub.add_parser("make-smoke").set_defaults(run=make_smoke)
    p = sub.add_parser("prepare-data")
    p.add_argument("--src", type=Path, required=True)
    p.set_defaults(run=prepare_data)
    p = sub.add_parser("add-photos", help="add phone photos of dev documents: --photo 08=IMG_0001.jpg (repeatable)")
    p.add_argument("--dev", type=Path, required=True)
    p.add_argument("--photo", action="append", required=True, metavar="DOC_ID=FILE")
    p.set_defaults(run=add_photos)
    p = sub.add_parser("probe")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(run=probe)
    p = sub.add_parser("sweep")
    p.add_argument("--engine", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--long-edge", type=int)
    for flag in ("--halves", "--sharper", "--layer"):
        p.add_argument(flag, type=int, choices=[0, 1])
    p.add_argument("--model")
    p.add_argument("--max-tokens", type=int)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--vram-cmd")
    p.set_defaults(run=sweep)
    p = sub.add_parser("sweep-report")
    p.add_argument("--sweeps", type=Path, required=True)
    p.add_argument("--reads", type=Path, required=True)
    p.set_defaults(run=sweep_report)
    p = sub.add_parser("template-run")
    p.add_argument("--name", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--slot", type=int, default=8, help="port 8200 + slot and its own Redis database; bench_vlm_input.py uses the low ones")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--timeout-min", type=float, default=90)
    p.add_argument("--expect-reader", help="fail unless at least one page was read by this path, e.g. vlm")
    p.set_defaults(run=template_run)
    p = sub.add_parser("app-report")
    p.add_argument("--app", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(run=app_report)
    p = sub.add_parser("failures")
    p.add_argument("--reads", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--engines", default="page_qwen3vl,page_glmocr")
    p.add_argument("--extra", action="append", default=[], metavar="NAME=FILE")
    p.set_defaults(run=failures)
    args = ap.parse_args()
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
