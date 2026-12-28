"""Aggregate routing comparison for the verified DEV suite.

The field labels refer to the first AWB page. For other pages, the all-pages
run supplies independent extraction evidence, not human-verified page roles.
Keep doc IDs, recognized values and raw outcomes out of the published report.
"""
from collections import Counter
from pathlib import Path
import argparse
import json

from scripts.score_real import score


def compare(baseline: dict, routed: dict, manifest: list, expected_pages: dict) -> dict:
    if baseline.get("template_switches") != routed.get("template_switches"):
        raise ValueError("Template switches differ")
    for run in (baseline, routed):
        if set(run["docs"]) != set(expected_pages):
            raise ValueError("Document coverage differs")

    report = {}
    for mode, run in (("all_pages", baseline), ("routing", routed)):
        field_scores = score(run, "dev")
        if not field_scores["labels_verified"]:
            raise ValueError("Expected verified DEV labels")
        totals = {k: Counter() for k in ("digital", "scan")}
        roles = {k: Counter() for k in totals}
        for entry in manifest:
            did, kind = entry["doc_id"], entry["kind"]
            counts = totals[kind]
            doc = run["docs"][did]
            pages = doc.get("routing_pages") or []
            if doc["status"] != "ok" or [p["index"] for p in pages] != list(range(expected_pages[did])):
                raise ValueError("A document or its original page outcomes are missing")
            base_pages = baseline["docs"][did]["routing_pages"]
            counts["documents"] += 1
            counts["pages"] += len(pages)
            counts["worker_s"] += doc["seconds"]
            counts["queue_s"] += doc["queue_s"]
            for k, seconds in (doc.get("batch_timing") or {}).items():
                counts[k] += seconds
            for i, (page, base_page) in enumerate(zip(pages, base_pages, strict=True)):
                route = page["routing"] or {}
                role = route.get("classification", "unclassified")
                roles[kind][role] += 1
                skipped = route.get("state") == "skipped"
                counts["skip_candidates"] += bool(route.get("skip_candidate"))
                counts["skipped"] += skipped
                counts["extracted"] += not skipped
                counts["reader_failures"] += bool(page["engines_down"])
                counts["protected_pages"] += i == 0 or base_page["template_matched"] or base_page["waybill_evidence"]
                counts["missed_labelled_pages"] += skipped and i == 0
                counts["missed_baseline_awb_candidates"] += skipped and (base_page["template_matched"] or base_page["waybill_evidence"])
                counts["missed_continuation_candidates"] += skipped and role == "continuation"
                counts["lost_baseline_evidence"] += (not skipped and
                    (base_page["template_matched"] or base_page["waybill_evidence"]) and
                    not (page["template_matched"] or page["waybill_evidence"]))
        report[mode] = {"batch_wall_s": run["batch_seconds"], "by_input": {}}
        for kind, counts in totals.items():
            report[mode]["by_input"][kind] = {
                **counts,
                "worker_s_per_source_page": round(counts["worker_s"] / counts["pages"], 1),
                "routing_roles": roles[kind],
                **{k: field_scores["by_kind"][kind].get(k, 0) for k in ("fields", "right", "auto", "wrong_auto")},
            }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--routed", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--pages", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    inputs = [json.loads(p.read_text(encoding="utf-8-sig"))
              for p in (args.baseline, args.routed, args.manifest, args.pages)]
    metrics = compare(*inputs)
    args.out.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
