"""Post-inference DEV diagnostics. Only fixed field names, categories and counts leave the scorer."""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from pathlib import Path

from app.schemas.document_types import AIR_WAYBILL
from app.utils.compare import normalise, values_agree

FIELDS = frozenset(AIR_WAYBILL.fields)
KINDS = ("digital", "scan", "photo")


def mismatch(field, got, expected, labels):
    """Describe observable differences, never infer a cause from edit distance."""
    a, b = normalise(field, got), normalise(field, expected)
    if not b:
        return "filled_blank"
    if not a:
        return "omitted"
    if any(other != field and value.strip() and values_agree(field, got, value)
           for other, value in labels.items()):
        return "matches_other_field"
    x, y = ("".join(c for c in s if c.isalnum()) for s in (a, b))
    if x and x == y:
        return "punctuation_or_spacing"
    if a in b:
        return "partial"
    if b in a:
        return "extra_text"
    if len(a) == len(b) and sum(i != j for i, j in zip(a, b)) == 1:
        return "one_substitution"
    return "other_difference"


def analyse(manifest, rows, docs, evidence=None):
    kinds = {m["doc_id"]: m["kind"] for m in manifest}
    if not kinds or len(kinds) != len(manifest) or set(docs) != set(kinds) or set(kinds.values()) - set(KINDS):
        raise ValueError("Invalid DEV coverage")
    labels = {key: {} for key in kinds}
    for r in rows:
        d, f = r["doc_id"], r["field_id"]
        if (d not in labels or f not in FIELDS or f in labels[d] or not (r["verified_by"] or "").strip()
                or not isinstance(r["value"], str)):
            raise ValueError("Duplicate, unexpected or unverified label")
        labels[d][f] = r["value"]
    counts, errors = {}, Counter()
    for d, kind in kinds.items():
        doc = docs[d]
        if labels[d].keys() != FIELDS or doc["status"] != "ok" or doc["fields"].keys() != FIELDS:
            raise ValueError("Incomplete run or label grid")
        totals = counts.setdefault(kind, dict(fields=0, right=0, auto=0, wrong_auto=0))
        for field, want in labels[d].items():
            item = doc["fields"][field]
            got = item["value"] or ""
            right = values_agree(field, got, want)
            auto = item["tier"] == "auto"
            totals["fields"] += 1
            totals["right"] += int(right)
            totals["auto"] += int(auto)
            totals["wrong_auto"] += int(auto and not right)
            if not right:
                readers = evidence(doc, field, want) if evidence else None
                if readers is not None and (type(readers) is not int or not 0 <= readers <= 7):
                    raise ValueError("Invalid reader mask")
                errors[kind, field, mismatch(field, got, want, labels[d]), auto, readers] += 1
    return {"counts": counts, "errors": [
        dict(kind=k, field=f, difference=t, auto=a, reader_mask=r, count=n)
        for (k, f, t, a, r), n in errors.items()
    ]}


def from_dev(dev, result, evidence=None):
    manifest = json.loads((dev / "manifest.json").read_text(encoding="utf8"))
    with (dev / "labels.csv").open(encoding="utf-8-sig", newline="") as stream:
        return analyse(manifest, csv.DictReader(stream), result["docs"], evidence)


if __name__ == "__main__":
    try:
        run = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
        print(json.dumps(from_dev(Path("data/eval_real/dev"), run)))
    except Exception:
        sys.exit("DEV diagnostic refused invalid or incomplete inputs")
