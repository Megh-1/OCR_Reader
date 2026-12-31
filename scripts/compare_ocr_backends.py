#!/usr/bin/env python
"""
Tesseract vs PaddleOCR on the same rendered pages (10-day guide, Day 4 step 3). Benchmark only: nothing here changes the app.

Both arms read the SAME page image (data/eval_real/<split>/<doc_id>.png, the scorer's render) through the app's own whole-page reader
(app.modules.locate), so the only thing that differs is the OCR backend. For every labelled field the script asks, per arm:

    found    the label's words are on the page as the arm read it (whole-word substring of the squashed page text)
    fuzzy    the grounding rule of the tiers would accept it (partial ratio >= GROUNDED_FUZZY)
    located  locate() finds a run of words for it, giving a box

and, where both arms located a field, how far apart their boxes are (IoU of the union boxes). Tight codes (AWB number, airport and
carrier codes, weights, dates, ...) are reported on their own because that is where word splitting and merging bite.

A PaddleOCR read that fails, comes back empty or is unavailable falls back to Tesseract inside the app. Such a page is ONE observation:
it is counted under paddle_fallback_pages, and its fields are excluded from the paired comparison instead of being scored twice as
Tesseract. Never treat the two arms as independent votes.

Output: aggregate counts only, by input kind. No values, no document ids, no page text.

    OCR_BACKEND is ignored; both backends are called explicitly.
    python scripts/compare_ocr_backends.py --split dev --out ocr_compare.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.modules import locate, paddle_ocr
from app.modules.grounding import GROUNDED_FUZZY, PageText, _squash
from app.modules.page_reader import FIELD_IDS
from scripts.score_real import EVAL, KINDS, load_split

BACKENDS = ("tesseract", "paddleocr")
# Short codes where one split or merged character changes the value.
TIGHT = frozenset(
    {
        "awb_number",
        "agent_iata_code",
        "airport_of_departure",
        "airport_of_destination",
        "destination_code",
        "first_carrier_code",
        "flight_date",
        "currency",
        "charges_code",
        "pieces_rcp",
        "gross_weight",
        "rate_class",
        "chargeable_weight",
        "hs_code",
        "executed_date",
    }
)
Box = tuple[float, float, float, float]


def _union(lines: list[list[float]]) -> Box | None:
    if not lines:
        return None
    return (
        min(b[0] for b in lines),
        min(b[1] for b in lines),
        max(b[2] for b in lines),
        max(b[3] for b in lines),
    )


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / area if area > 0 else 0.0


def read(
    backend: str, image_bytes: bytes
) -> tuple[tuple[locate.Word, ...], float, bool]:
    """The page's words as `backend` reads them, the seconds it took, and whether PaddleOCR actually answered (always True for Tesseract)."""
    before = paddle_ocr.counters()["successful"]
    t0 = time.perf_counter()
    # The uncached function: both arms must really read the page, and the app's cache is keyed on the backend anyway.
    words = locate._words_cached.__wrapped__(backend, image_bytes)
    seconds = time.perf_counter() - t0
    answered = backend != "paddleocr" or paddle_ocr.counters()["successful"] > before
    return tuple((t, b) for t, b, _c in words), seconds, answered


def judge(words: tuple[locate.Word, ...], value: str) -> dict[str, Any]:
    hay = _squash(" ".join(t for t, _ in words))
    needle = _squash(value)
    page = PageText(layer="", ocr=hay)
    return {
        "found": bool(needle) and f" {needle} " in f" {hay} ",
        "fuzzy": page.best_score(value) >= GROUNDED_FUZZY,
        "box": _union(locate.locate(words, value)),
    }


def compare(split: str) -> dict[str, Any]:
    if split == "test":
        raise SystemExit(
            "data/eval_real/test is spent only by scripts/run_final_test.py"
        )
    manifest, labels, verified = load_split(split)
    paddle_ocr.reset_counters()
    pages: dict[str, dict[str, Any]] = {k: defaultdict(float) for k in KINDS}
    seconds: dict[str, dict[str, list[float]]] = {
        k: {b: [] for b in BACKENDS} for k in KINDS
    }
    groups = ("all", "tight")
    tally: dict[str, dict[str, dict[str, int]]] = {
        k: {g: defaultdict(int) for g in groups} for k in KINDS
    }
    ious: dict[str, dict[str, list[float]]] = {
        k: {g: [] for g in groups} for k in KINDS
    }
    for entry in manifest:
        kind = entry["kind"]
        image = (EVAL / split / f"{entry['doc_id']}.png").read_bytes()
        reads = {b: read(b, image) for b in BACKENDS}
        p = pages[kind]
        p["pages"] += 1
        for b in BACKENDS:
            seconds[kind][b].append(reads[b][1])
            p[f"{b}_words"] += len(reads[b][0])
        if not reads["paddleocr"][2]:
            # Fallback: the Paddle arm IS the Tesseract read. One observation; leave the page out of the paired comparison.
            p["paddle_fallback_pages"] += 1
            continue
        for fid in FIELD_IDS:
            value = (labels.get(entry["doc_id"], {}).get(fid) or "").strip()
            if not value:
                continue
            res = {b: judge(reads[b][0], value) for b in BACKENDS}
            for g in groups:
                if g == "tight" and fid not in TIGHT:
                    continue
                t = tally[kind][g]
                t["fields"] += 1
                for test in ("found", "fuzzy"):
                    a, c = res["tesseract"][test], res["paddleocr"][test]
                    t[f"{test}_tesseract"] += a
                    t[f"{test}_paddleocr"] += c
                    t[f"{test}_only_tesseract"] += (
                        a and not c
                    )  # discordant pairs: the numbers that decide a paired comparison
                    t[f"{test}_only_paddleocr"] += c and not a
                ta, pa = res["tesseract"]["box"], res["paddleocr"]["box"]
                t["located_tesseract"] += ta is not None
                t["located_paddleocr"] += pa is not None
                if ta is not None and pa is not None:
                    ious[kind][g].append(_iou(ta, pa))
    out: dict[str, Any] = {
        "split": split,
        "labels_verified": verified,
        "paddle_counters": paddle_ocr.counters(),
        "rapidocr_version": paddle_ocr.RAPIDOCR_VERSION,
        "kinds": {},
    }
    for kind in KINDS:
        if not pages[kind]["pages"]:
            continue
        k: dict[str, Any] = {key: int(v) for key, v in pages[kind].items()}
        for b in BACKENDS:
            s = seconds[kind][b]
            k[f"{b}_s_per_page_median"] = round(statistics.median(s), 2) if s else None
        for g in groups:
            t = dict(tally[kind][g])
            vals = ious[kind][g]
            t["box_iou_median"] = round(statistics.median(vals), 3) if vals else None
            t["box_iou_below_0_5"] = sum(v < 0.5 for v in vals)
            k[g] = t
        out["kinds"][kind] = k
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--split", default="dev", choices=["dev"])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if (
        paddle_ocr._engine() is None
    ):  # the module's own loader: version pin checked, failure cached and logged
        raise SystemExit(
            "PaddleOCR is not installed or failed to start: install requirements-paddleocr.txt first"
        )
    result = compare(args.split)
    args.out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(
        json.dumps(
            {k: v.get("all", {}).get("fields") for k, v in result["kinds"].items()}
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
