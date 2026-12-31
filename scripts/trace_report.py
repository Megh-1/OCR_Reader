"""
Counts-only report from a benchmark read trace (app/modules/read_trace.py). Benchmark only.

Joins each worker page record to the batch status on (batch id, document position, page index), never on values, so pages with identical
output cannot collide (the v14 observer's flaw). Then, inside this process only:
  pages     every source page accounted for: traced, missing, duplicated (a retried document), raised
  calls     every expected reader call: by engine, page category (scored = first page, other), failure class per attempt, retry outcome
  targets   every verified (document, field) of the scored page, right at each stage: the primary engine's raw value, after label rules,
            after the second-reader fallback, after template formatting, final; transitions between stages; presence of each raw
            reader's key (missing vs explicit blank vs a value); which raw readers matched a final miss (mask: 1 primary, 2 another
            page engine, 4 the template read)
  selector  CANDIDATE_SELECTOR (shadow or on) only: each target from after template formatting to the selector's choice, overall and
            for blank and non-blank labels; fills of a blank (false when the label is blank), erased values, and each field's reason
  reread    CROP_REREAD (shadow or on) only: each target from before to after the reread, overall and for blank and non-blank labels;
            fields reread by trigger, calls, failed and blank rereads, rereads equal to the label, kept (right or wrong), fixes,
            regressions, and the seconds the rereads added
  cost      summed worker seconds per page and peak RSS per worker process
Agreement is production values_agree, applied after every decision is already made: it scores, it never selects.
Only fixed field names, categories and counts are returned. No value, label, file name, document id or page key leaves this module.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from itertools import pairwise
from pathlib import Path
from typing import Any

from app.utils.compare import values_agree

try:  # imported as scripts.trace_report (tests) or from scripts/ on sys.path (bench_vlm_input.py)
    from scripts.dev_diagnostics import FIELDS, mismatch
except ImportError:  # pragma: no cover
    from dev_diagnostics import FIELDS, mismatch

PAGE_COUNTS = ("expected", "traced", "missing", "duplicated", "raised", "unexpected", "foreign_records", "documents_failed", "documents_missing")
TRANSITIONS = ("unchanged", "right_to_wrong", "wrong_to_right", "wrong_to_other_wrong")
STAGES = ("raw_primary", "post_label_rules", "post_fallback", "post_template", "final")
CATEGORIES = ("scored", "other")
SELECTOR_COUNTS = ("fills", "false_fills", "erased", "changed")
REREAD_COUNTS = ("reread", "calls", "failed", "blank", "read_right", "kept", "kept_right", "kept_wrong", "fixes", "regressions")


def _transition(right_a: bool, right_b: bool, a: str | None, b: str | None) -> str:
    if right_a and not right_b:
        return "right_to_wrong"
    if not right_a and right_b:
        return "wrong_to_right"
    if not right_a and a != b:
        return "wrong_to_other_wrong"
    return "unchanged"


def load(trace_dir: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(trace_dir.glob("*.json"))]


def _outcome(attempts: list[str]) -> str:
    if not attempts:
        return "not_attempted"
    if attempts[-1].endswith("ok"):
        return "ok_first" if len(attempts) == 1 else "ok_after_retry"
    return "failed"


def _primary(record: dict) -> str | None:
    """The engine the pipeline treated as primary: the first expected engine that answered (page_pipeline.read_page_first)."""
    for name in record.get("expected_engines") or []:
        if record["raw"].get(name, {}).get("ok"):
            return name
    return None


def _stage_values(record: dict | None) -> dict[str, Mapping[str, str] | None]:
    if record is None:
        return {s: None for s in STAGES}
    primary = _primary(record)
    out: dict[str, Mapping[str, str] | None] = {
        "raw_primary": record["raw"][primary]["values"] if primary else None,
        **{s: record["stages"].get(s) for s in ("post_label_rules", "post_fallback", "post_template")},
        "final": {f: v["value"] for f, v in record["final"].items()} if record.get("final") is not None else None,
    }
    return out


def report(traces: Iterable[dict], status: dict, kinds: Mapping[str, str], labels: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    """`status`: the batch status (GET /documents/batch/{id}/status). `kinds`/`labels`: the verified DEV manifest and labels by doc id."""
    if set(labels) != set(kinds) or any(set(v) != FIELDS for v in labels.values()):
        raise ValueError("incomplete verified label grid")
    batch_id = status["batch_id"]
    docs = {d["index"]: d for d in status["documents"]}
    by_page: dict[tuple[int, int], list[dict]] = defaultdict(list)
    foreign = 0
    for t in traces:
        if t["batch_id"] != batch_id:
            foreign += 1  # the warm-up batch, or another run's leftovers
            continue
        by_page[t["position"], t["page_index"]].append(t)
    pages: Counter[str] = Counter({name: 0 for name in PAGE_COUNTS})  # every count reported, zeros included
    pages["foreign_records"] = foreign
    # A labelled document the batch does not have would otherwise drop its targets from every count without a sign of it.
    pages["documents_missing"] = len(set(kinds) - {Path(d["filename"]).stem for d in docs.values()})
    chosen: dict[tuple[int, int], dict] = {}
    for position, d in docs.items():
        pages["documents_failed"] += int(d.get("status") != "completed")
        for i in range(d.get("page_count") or 1):  # a document that failed before counting its pages still has a first page
            records = by_page.pop((position, i), [])
            pages["expected"] += 1
            if not records:
                pages["missing"] += 1
                continue
            pages["traced"] += 1
            pages["duplicated"] += int(len(records) > 1)
            chosen[position, i] = max(records, key=lambda r: r["document_attempt"])  # a retried document redoes only unfinished pages
            pages["raised"] += int(chosen[position, i]["error"] is not None)
            pages[f"path_{chosen[position, i]['path']}"] += 1
    pages["unexpected"] = sum(len(v) for v in by_page.values())  # a page index the status does not have

    calls: Counter[tuple] = Counter()
    attempts: Counter[tuple] = Counter()
    unavailable_pages: Counter[str] = Counter()
    for (_, i), r in chosen.items():
        category = "scored" if i == 0 else "other"
        expected = r.get("expected_engines")
        if expected is None:
            calls["no_page_mode", category, "-"] += 1
            continue
        made = {c["engine"]: c for c in r["calls"]}
        down = False
        for engine in expected:
            call = made.get(engine)
            outcome = _outcome(call["attempts"]) if call else "missing_call"
            calls[engine, category, outcome] += 1
            down |= outcome in ("failed", "missing_call", "not_attempted")
            for a in call["attempts"] if call else ():
                attempts[engine, category, a] += 1
        unavailable_pages[category] += int(down)

    by_kind: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    misses: Counter[tuple] = Counter()
    seen: set[tuple[str, str]] = set()
    for position, d in docs.items():
        doc_id = Path(d["filename"]).stem
        if doc_id not in kinds:
            continue
        kind, record = kinds[doc_id], chosen.get((position, 0))
        values = _stage_values(record)
        final_tiers = {f: v["tier"] for f, v in (record or {}).get("final", {}).items()} if record and record.get("final") else {}
        response = ((d.get("result") or {}).get("pages") or [{}])[0].get("result") or {}
        response_values = {f: v.get("value") or "" for f, v in (response.get("fields") or {}).items()}
        primary = _primary(record) if record else None
        for field, want in labels[doc_id].items():
            if (doc_id, field) in seen:
                raise ValueError("duplicate verified target")
            seen.add((doc_id, field))
            k = by_kind[kind]
            for a, b in pairwise(STAGES):
                k[f"{a}->{b}"].update({t: 0 for t in TRANSITIONS})
            k["targets"]["fields"] += 1
            right = {}
            for s in STAGES:
                got = values[s].get(field) if values[s] is not None else None
                right[s] = got is not None and values_agree(field, got, want)
                k["right"][s] += int(right[s])
                k["stage_missing"][s] += int(got is None)
            for a, b in pairwise(STAGES):
                ga, gb = (values[x].get(field) if values[x] is not None else None for x in (a, b))
                k[f"{a}->{b}"][_transition(right[a], right[b], ga, gb)] += 1
            chosen_values = (record or {}).get("stages", {}).get("selector")
            if chosen_values is not None:  # the selector ran on this page: compare its choice with what it chose from
                before = values["post_template"].get(field) if values["post_template"] is not None else None
                after = chosen_values.get(field)
                right_after = after is not None and values_agree(field, after, want)
                label = "blank_label" if not want.strip() else "nonblank_label"
                for group in ("selector:all", f"selector:{label}"):
                    k[group].update({t: 0 for t in TRANSITIONS})
                    k[group][_transition(right["post_template"], right_after, before, after)] += 1
                s = k["selector"]
                s.update({c: 0 for c in SELECTOR_COUNTS})
                filled = not (before or "").strip() and bool((after or "").strip())
                s["fills"] += int(filled)
                s["false_fills"] += int(filled and not want.strip())
                s["erased"] += int(bool((before or "").strip()) and not (after or "").strip())
                s["changed"] += int((before or "") != (after or ""))
                k["selector_reasons"][(record.get("selector_reasons") or {}).get(field, "not_recorded")] += 1
            reread_values = (record or {}).get("stages", {}).get("reread")
            if reread_values is not None:  # CROP_REREAD ran on this page
                before = record["stages"].get("pre_reread", {}).get(field)
                after = reread_values.get(field)
                right_before = before is not None and values_agree(field, before, want)
                right_after = after is not None and values_agree(field, after, want)
                label = "blank_label" if not want.strip() else "nonblank_label"
                for group in ("reread:all", f"reread:{label}"):
                    k[group].update({t: 0 for t in TRANSITIONS})
                    k[group][_transition(right_before, right_after, before, after)] += 1
                r = k["reread"]
                r.update({c: 0 for c in REREAD_COUNTS})
                k["reread_seconds"]["added"] += 0.0  # reported even when nothing was reread
                got = (record.get("rereads") or {}).get(field)
                if got is not None:
                    k["reread_triggers"][got["trigger"]] += 1
                    k["reread_seconds"]["added"] += got["seconds"]
                    read = got["value"]
                    r["reread"] += 1
                    r["calls"] += int(bool(got["attempts"]))
                    r["failed"] += int(read is None)
                    r["blank"] += int(read is not None and not read.strip())
                    r["read_right"] += int(read is not None and values_agree(field, read, want))
                    r["kept"] += int(got["kept"])
                    r["kept_right"] += int(got["kept"] and right_after)
                    r["kept_wrong"] += int(got["kept"] and not right_after)
                    r["fixes"] += int(not right_before and right_after)
                    r["regressions"] += int(right_before and not right_after)
            final_value = values["final"].get(field) if values["final"] is not None else None
            if final_value is not None and response_values.get(field, "") != final_value:
                k["targets"]["trace_response_mismatch"] += 1  # the observer must see exactly what the response carries
            tier = final_tiers.get(field)
            k["targets"]["auto"] += int(tier == "auto")
            k["targets"]["wrong_auto"] += int(tier == "auto" and not right["final"])
            blank = "blank_label" if not want.strip() else "nonblank_label"
            for name, raw in (record or {}).get("raw", {}).items():
                role = "primary" if name == primary else ("template" if name.startswith("template_") else "other_page_engine")
                v = raw["values"].get(field, "")
                state = ("failed_call" if not raw["ok"] else "missing_key" if field not in raw["present"]
                         else "explicit_blank" if not v.strip() else "value")
                k["presence"][f"{role}:{blank}:{state}"] += 1
            if not right["final"]:
                mask = 0
                for name, raw in (record or {}).get("raw", {}).items():
                    if raw["ok"] and values_agree(field, raw["values"].get(field, ""), want):
                        mask |= 1 if name == primary else (4 if name.startswith("template_") else 2)
                got = final_value or ""
                misses[kind, field, mismatch(field, got, want, labels[doc_id]), tier == "auto", mask] += 1

    seconds = [r["seconds"] for r in chosen.values()]
    peak = defaultdict(float)
    for r in chosen.values():
        if r.get("peak_rss_mib") is not None:
            peak[r["pid"]] = max(peak[r["pid"]], r["peak_rss_mib"])
    return {
        "pages": dict(pages),
        "unavailable_reader_pages": dict(unavailable_pages),
        "calls": [{"engine": e, "category": c, "outcome": o, "count": n} for (e, c, o), n in sorted(calls.items())],
        "attempts": [{"engine": e, "category": c, "attempt": a, "count": n} for (e, c, a), n in sorted(attempts.items())],
        "targets": {kind: {name: {key: round(n, 2) if isinstance(n, float) else n for key, n in c.items()} for name, c in groups.items()}
                    for kind, groups in by_kind.items()},
        "unique_targets": len(seen),
        "misses": [{"kind": k, "field": f, "difference": t, "auto": a, "reader_mask": m, "count": n} for (k, f, t, a, m), n in sorted(misses.items())],
        "cost": {"worker_seconds": round(sum(seconds), 1), "pages": len(seconds),
                 "worker_s_per_page": round(sum(seconds) / len(seconds), 2) if seconds else None,
                 "peak_rss_mib_per_worker": sorted(peak.values())},
    }


def healthy(rep: dict) -> list[str]:
    """Why a traced run may not be promoted: an incomplete grid or any failed reader call. Empty = healthy."""
    p, problems = rep["pages"], []
    for name in ("missing", "raised", "unexpected", "duplicated", "documents_missing"):
        if p.get(name):
            problems.append(f"pages_{name}={p[name]}")
    bad = sum(c["count"] for c in rep["calls"] if c["outcome"] in ("failed", "missing_call", "not_attempted"))
    if bad:
        problems.append(f"reader_calls_failed={bad}")
    mismatched = sum(g.get("targets", {}).get("trace_response_mismatch", 0) for g in rep["targets"].values())
    if mismatched:
        problems.append(f"trace_response_mismatch={mismatched}")
    return problems
