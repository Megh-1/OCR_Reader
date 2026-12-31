#!/usr/bin/env python
"""
Step 4: tiers for each reader configuration on DEV, from saved reads (no model is called here).

    python scripts/eval_configs.py --primary data/eval_real/results/page_qwen3vl_dev_ABCD.json --second data/eval_real/results/page_glmocr_dev_G2.json \
        --crop data/eval_real/results/app_dev.json [--second-name page_glmocr] [--out-dir data/eval_real/results/configs] [--append docs/reader-results.md]

Configurations: each page engine alone (nothing can be auto: no second reader), primary+second page engine, primary+crop, primary+second+crop.
The crop reads are the template path's (text layer or Tesseract) from a run_eval_real.py result; they exist only for a page whose template matched.
Dev only (the page text it grounds against is the scorer's cache; the page words for field association are cached beside it).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.modules import page_pipeline, page_prep  # noqa: E402
from app.modules.field_grounding import PageLayout  # noqa: E402
from app.modules.ingestion import extract_text_layers  # noqa: E402
from app.modules.page_tiers import tier_fields  # noqa: E402
from app.modules.preprocessing import preprocess_image  # noqa: E402
from scripts.score_real import EVAL, _page_text, load_split, score, table  # noqa: E402
from scripts.seed_templates import AIR_WAYBILL  # noqa: E402


_IMAGES: dict[tuple[str, str], tuple[bytes, object]] = {}


def _page_image(split: str, entry: dict):
    """The upright, processed page the app reads words from, and the page's text layer (None for a scan)."""
    key = (split, entry["doc_id"])
    if key not in _IMAGES:
        d = EVAL / split
        layers = extract_text_layers((d / entry["file"]).read_bytes()) if entry["file"].endswith(".pdf") else []
        layer = layers[0] if layers else None
        page = page_prep.prepare_page((d / f"{entry['doc_id']}.png").read_bytes(), layer).image_bytes
        _IMAGES[key] = (preprocess_image(page, deskew=layer is None).field_image_bytes, layer)
    return _IMAGES[key]


def _layout(split: str, entry: dict, values: dict[str, str]):
    """The page's words and headings as the app builds them (upright, processed page; text layer or one Tesseract pass; headings OCR
    missed read again around the values), words cached."""
    cache = EVAL / split / "_pagewords" / f"{entry['doc_id']}.json"
    image, layer = _page_image(split, entry)
    if cache.exists():
        words = [(t, tuple(b)) for t, b in json.loads(cache.read_text(encoding="utf-8"))]
    else:
        words = page_pipeline.page_words(image, layer) or []
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(json.dumps(words), encoding="utf-8")
    return page_pipeline.reread_headings(PageLayout(words, AIR_WAYBILL.fields), values, image)


_TEMPLATE_READS: dict[tuple[str, str], object] = {}


def _template_read(split: str, entry: dict):
    """The template reader run in-process on the page, as process_page runs it (orientation, preprocessing, identification with its
    alignment, extract_page_fields): its PageExtraction - values, and the template scan when TEMPLATE_ASSIGN=grow - or None when no
    template matched. Needs the database with the seeded templates. Cached per document."""
    from app.modules import pipeline
    from app.modules.template_store import get_template_version
    from app.modules.type_identification import identify_document_type

    key = (split, entry["doc_id"])
    if key not in _TEMPLATE_READS:
        d = EVAL / split
        pages, _meta, layers = pipeline.prepare_document((d / entry["file"]).read_bytes(), entry["file"], None)
        layer = layers[0]
        page = page_prep.prepare_page(pages[0], layer).image_bytes
        generic = preprocess_image(page, deskew=layer is None)
        ident = identify_document_type(generic.image_bytes, None)
        template = get_template_version(ident.template_id, ident.version) if ident.confirmed else None
        _TEMPLATE_READS[key] = pipeline.extract_page_fields(template, page, generic, layer, ident.alignment) if template is not None else None
    return _TEMPLATE_READS[key]


def build(primary: dict, seconds: dict[str, dict], name: str, split: str = "dev", template_scan: bool = False) -> dict:
    manifest, _labels, _v = load_split(split)
    docs = {}
    for entry in manifest:
        d = primary["docs"].get(entry["doc_id"])
        if not d or d.get("status") != "ok":
            docs[entry["doc_id"]] = {"status": "failed"}
            continue
        others = {}
        for sname, sres in seconds.items():
            sd = sres["docs"].get(entry["doc_id"])
            if sd and sd.get("status") == "ok":
                others[sname] = {fid: f["value"] for fid, f in sd["fields"].items()}
        scan = None
        if template_scan and "crop" in seconds:  # the template reader runs here, on this code, instead of the saved crop reads
            read = _template_read(split, entry)
            others.pop("crop", None)
            if read is not None:
                others["crop"] = {fid: e.raw_text for fid, e in read.fields.items()}
                scan = read.scan
        tiers = tier_fields(AIR_WAYBILL, {fid: (f["value"], f.get("source_text", "")) for fid, f in d["fields"].items()}, d["reader"], others, _page_text(split, entry),
                           _layout(split, entry, {fid: f["value"] for fid, f in d["fields"].items()}), scan=scan, template_reader="crop" if scan is not None else None,
                           page_engines=[n for n in others if n != "crop"])
        docs[entry["doc_id"]] = {
            "status": "ok", "template_id": None,
            "fields": {fid: {"value": t.value, "tier": t.tier, "engines": t.engines, "grounded": t.grounded, "associated": t.field_associated, "agreed": t.agreed, "reasons": t.reasons,
                             "association_source": getattr(t.association, "source", None), "template_flags": (t.template_box or {}).get("flags")} for fid, t in tiers.items()},
        }
    return {"config": name, "docs": docs}


def main() -> int:
    # Page words (_pagewords cache) and the template read follow OCR_BACKEND, and this replay never applies the app's experimental_ocr
    # cap, so under PaddleOCR it would overstate auto. Measure Paddle through the app (scripts/compare_ocr_backends.py) instead.
    if config.OCR_BACKEND != "tesseract":
        sys.exit(f"eval_configs.py measures the Tesseract backend only; OCR_BACKEND is {config.OCR_BACKEND!r}")
    ap = argparse.ArgumentParser()
    ap.add_argument("--primary", type=Path, required=True)
    ap.add_argument("--second", type=Path, required=True)
    ap.add_argument("--crop", type=Path, required=True)
    ap.add_argument("--primary-name", default="page_qwen3vl")
    ap.add_argument("--second-name", default="page_glmocr")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "data" / "eval_real" / "results" / "configs")
    ap.add_argument("--append", type=Path, default=None)
    ap.add_argument("--template-scan", action="store_true",
                    help="run the template reader in-process (this code, with --template-config's switches) instead of using --crop's saved reads; needs the seeded database")
    from scripts import template_switches

    template_switches.add_option(ap)
    args = ap.parse_args()
    switches = template_switches.apply(args.template_config)  # set explicitly, never the app's default
    if config.CROP_REREAD == "on":  # a reread needs the page engine; this replay only has saved reads, so it would measure it as off
        sys.exit("eval_configs.py replays saved reads and cannot make the crop reread; measure CROP_REREAD=on with bench_vlm_input.py")
    load = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    primary, second, crop = load(args.primary), load(args.second), load(args.crop)
    configs = [
        (f"{args.primary_name} alone", primary, {}),
        (f"{args.second_name} alone", second, {}),
        (f"{args.primary_name} + {args.second_name}", primary, {args.second_name: second}),
        (f"{args.primary_name} + crop (template path)", primary, {"crop": crop}),
        (f"{args.primary_name} + {args.second_name} + crop", primary, {args.second_name: second, "crop": crop}),
    ]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "template_switches.json").write_text(json.dumps(switches, indent=1), encoding="utf-8")
    chunks = []
    for name, prim, seconds in configs:
        res = build(prim, seconds, name, template_scan=args.template_scan)
        (args.out_dir / (name.replace(" ", "_").replace("+", "and").replace("(", "").replace(")", "") + ".json")).write_text(json.dumps(res, indent=1), encoding="utf-8")
        sc = score(res, "dev")
        chunks.append(table(name, sc))
        print(chunks[-1] + "\n")
    if args.append:
        with args.append.open("a", encoding="utf-8") as fh:
            fh.write(f"\n## Tiers per configuration (Step 4), DEV, template switches {switches['name']}\n\n" + "\n\n".join(chunks) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
