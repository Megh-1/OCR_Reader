#!/usr/bin/env python
"""
Builds the ROBUSTNESS set: degraded copies of real DEV page images (rotated, skewed, photographed, blurred, darkened, low-resolution) for the
raw-vs-preprocessed VLM benchmark (scripts/bench_vlm_input.py --set robustness). CPU only.

    python scripts/make_robustness_set.py [--src data/eval_real/dev] [--out data/eval_robustness] [--docs 08,12]

EVERYTHING WRITTEN HERE IS SYNTHETIC. Each page is a real DEV page put through a known transform, so the right answers are the source document's own
draft labels; but it is not a document anybody scanned or photographed, so a number measured on it says how a pipeline step copes with that transform and
NEVER how accurate the app is on real documents. The benchmark prints its tables under a "SYNTHETIC - NOT ACCURACY" heading and writes them to their own
file; keep them out of docs/reader-results.md's real-document tables. The test split is refused. The folder is under data/ and is never committed.

Layout written:  <out>/manifest.json  [{"doc_id": "08__rot90", "file": "08__rot90.png", "source_doc": "08", "transform": "rot90", "synthetic": true}, ...]
                 <out>/<doc_id>.png
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from tests.page_fixtures import blurred, darkened, photographed, skewed, turned_ccw  # noqa: E402

# name -> (function of the RGB page image, a one-line description). Each is a fixed, documented transform; none is tuned to any model.
TRANSFORMS = {
    "rot90": (lambda im: turned_ccw(im, 90), "scanned turned 90 degrees"),
    "rot180": (lambda im: turned_ccw(im, 180), "scanned upside down"),
    "rot270": (lambda im: turned_ccw(im, 270), "scanned turned 270 degrees"),
    "skew3": (lambda im: skewed(im, 3.0), "3 degrees of skew"),
    "skew7": (lambda im: skewed(im, 7.0), "7 degrees of skew"),
    "photo": (lambda im: photographed(im), "laid on a dark table, photographed at a slight angle"),
    "blur2": (lambda im: blurred(im, 2.0), "Gaussian blur, sigma 2 px at 200 dpi"),
    "dark": (lambda im: darkened(im, 0.5), "half the light"),
    "lowres": (lambda im: im.resize((im.width // 2, im.height // 2), Image.LANCZOS), "half the resolution (about 100 dpi)"),
}


def build(src: Path, out: Path, docs: list[str] | None) -> list[dict]:
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    for m in manifest:
        if docs and m["doc_id"] not in docs:
            continue
        page = src / f"{m['doc_id']}.png"
        if not page.exists():
            continue
        base = Image.open(page).convert("RGB")
        for name, (fn, what) in TRANSFORMS.items():
            doc_id = f"{m['doc_id']}__{name}"
            result = fn(base)
            result.save(out / f"{doc_id}.png", format="PNG", dpi=(200, 200) if name != "lowres" else (100, 100))
            entries.append({"doc_id": doc_id, "file": f"{doc_id}.png", "source_doc": m["doc_id"], "source_kind": m["kind"],
                            "transform": name, "what": what, "synthetic": True})
    (out / "manifest.json").write_text(json.dumps(entries, indent=1), encoding="utf-8")
    return entries


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, default=ROOT / "data" / "eval_real" / "dev")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "eval_robustness")
    ap.add_argument("--docs", default="", help="comma-separated source doc ids (default: every dev page that has a PNG)")
    args = ap.parse_args()
    parts = args.src.resolve().parts
    if "eval_real" in parts and "test" in parts:
        raise SystemExit("refused: the test split is never opened except by scripts/run_final_test.py")
    entries = build(args.src, args.out, [d for d in args.docs.split(",") if d] or None)
    print(f"{len(entries)} synthetic pages written to {args.out} ({len({e['source_doc'] for e in entries})} source documents x {len(TRANSFORMS)} transforms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
