#!/usr/bin/env python
"""
Page-quality measurements of a folder of page images (CPU only, no model, no database), to set the advisory thresholds in app/config.py from data.

    python scripts/quality_report.py data/eval_real/dev --pattern "*.png" [--out data/eval_real/results/quality_dev.json]

Prints one row per page (sharpness, brightness, contrast, estimated dpi, skew, orientation) and the min / median / max of each column. Pages are
read as they are (use page images, not PDFs). Never run it on data/eval_real/test: this script refuses that folder, because looking at the test
split's measurements to set a threshold would be leakage.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.modules.preprocessing import estimate_orientation  # noqa: E402
from app.modules.page_quality import assess_page  # noqa: E402

COLUMNS = ("sharpness", "mean", "contrast", "est_dpi_if_a4", "skew_deg", "orient_conf")


def row_of(report: dict) -> dict:
    b = report.get("brightness", {})
    return {
        "sharpness": report.get("sharpness"), "mean": b.get("mean"), "contrast": b.get("contrast"),
        "est_dpi_if_a4": report.get("est_dpi_if_a4"), "skew_deg": report.get("skew", {}).get("angle"),
        "orient_conf": report.get("orientation", {}).get("confidence"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--pattern", default="*.png")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if "eval_real" in args.folder.resolve().parts and "test" in args.folder.resolve().parts:
        raise SystemExit("refused: the test split is never opened except by scripts/run_final_test.py")

    from PIL import Image
    import numpy as np

    rows: dict[str, dict] = {}
    for path in sorted(args.folder.glob(args.pattern)):
        data = path.read_bytes()
        est = estimate_orientation(np.array(Image.open(path).convert("L")))
        rows[path.name] = assess_page(data, orientation=est)
    print(f"{'page':14s}" + "".join(f"{c:>15s}" for c in COLUMNS) + "   flags")
    for name, rep in rows.items():
        r = row_of(rep)
        print(f"{name:14s}" + "".join(f"{(r[c] if r[c] is not None else float('nan')):15.1f}" for c in COLUMNS) + "   " + ",".join(rep.get("flags", [])))
    for label, fn in (("min", min), ("median", statistics.median), ("max", max)):
        vals = {c: [row_of(r)[c] for r in rows.values() if row_of(r)[c] is not None] for c in COLUMNS}
        print(f"{label:14s}" + "".join(f"{(fn(vals[c]) if vals[c] else float('nan')):15.1f}" for c in COLUMNS))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
