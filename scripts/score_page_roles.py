"""Score page routing against human page roles (Day 6).

A shadow-routing pass reads every page and records, per page, what routing would have done. This compares that with roles a person
gave each page by reading it (page_roles.csv: doc_id, page_index, role, note). Skipping a page a person marked awb or continuation
is a missed bill: any one of them means skipping must stay off (docs/approval-policy.md keeps it behind PAGE_ROUTING).

    python scripts/score_page_roles.py <routing.json> <page_roles.csv> [--manifest manifest.json] [--out report.json]

routing.json: {doc_id: [{"index": int, "classification": str, "skip_candidate": bool, ...}, ...]}, as the Day 6 notebook writes it
(routing_shadow.json). The report holds counts plus the (doc_id, page_index) of each missed page: no value read from any page.

Exit code: 0 no bill page would be skipped, 1 at least one would, 2 the inputs could not be scored (nothing is concluded).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

HUMAN_ROLES = ("awb", "continuation", "attachment")
ROUTER_ROLES = ("awb", "continuation", "attachment", "uncertain", "not_routed")
# The app routes only packets of more than one page (app/modules/batch.py): a one-page document is always read and has no routing record.
NOT_ROUTED = "not_routed"
MUST_READ = ("awb", "continuation")  # a skip here loses part of a bill


@dataclass(frozen=True)
class RoutedPage:
    classification: str
    skip_candidate: bool


def _doc_key(raw: str) -> str:
    """Spreadsheets drop leading zeros ("01" -> "1", "001" -> "1"): compare numeric ids without them, padded to two digits."""
    raw = raw.strip()
    return raw.lstrip("0").zfill(2) if raw.isdecimal() else raw


def load_roles(path: Path) -> dict[tuple[str, int], str]:
    roles: dict[tuple[str, int], str] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not {"doc_id", "page_index", "role"} <= set(reader.fieldnames or ()):
            raise ValueError(f"{path.name}: the header must name doc_id, page_index and role")
        for n, row in enumerate(reader, start=2):
            if not any(row.values()):  # spreadsheets leave ",,," rows at the end
                continue
            doc_id, index = (row["doc_id"] or "").strip(), (row["page_index"] or "").strip()
            role = (row["role"] or "").strip().lower()
            # Cell contents are never echoed: a shifted column could put page text in any of them.
            if role not in HUMAN_ROLES:
                raise ValueError(f"{path.name} line {n}: role must be one of {HUMAN_ROLES}")
            if not doc_id or not index.isdecimal():
                raise ValueError(f"{path.name} line {n}: doc_id is empty or page_index is not a whole number")
            key = (_doc_key(doc_id), int(index))
            if key in roles:
                raise ValueError(f"{path.name} line {n}: page {key} is listed twice")
            roles[key] = role
    return roles


def load_routing(path: Path) -> dict[tuple[str, int], RoutedPage]:
    data = json.loads(path.read_text(encoding="utf-8"))
    pages: dict[tuple[str, int], RoutedPage] = {}
    seen: set[str] = set()
    for doc_id, doc_pages in data.items():
        # Two spellings of one id would overwrite each other, and a skip would vanish with the first.
        if (doc := _doc_key(doc_id)) in seen:
            raise ValueError(f"document {doc}: appears twice in the routing file under different spellings")
        seen.add(doc)
        indexes = [p["index"] for p in doc_pages]
        if not doc_pages or indexes != list(range(len(doc_pages))):
            raise ValueError(f"document {doc_id}: routing pages are not 0..n-1 in order ({len(doc_pages)} pages)")
        for p in doc_pages:
            cls = p.get("classification")
            if len(doc_pages) == 1 and cls is None and p.get("skip_candidate") is None:
                pages[(doc, 0)] = RoutedPage(NOT_ROUTED, False)  # read in full, never a skip candidate
                continue
            if cls not in ROUTER_ROLES:
                raise ValueError(f"document {doc_id} page {p['index']}: no routing classification (was the pass run with PAGE_ROUTING=shadow?)")
            # A missing flag must not read as "not skipped": that would hide a missed bill.
            if not isinstance(skip := p.get("skip_candidate"), bool):
                raise TypeError(f"document {doc_id} page {p['index']}: skip_candidate is missing or not true/false")
            pages[(doc, p["index"])] = RoutedPage(cls, skip)
    return pages


def score(roles: dict[tuple[str, int], str], routed: dict[tuple[str, int], RoutedPage], kinds: dict[str, str] | None = None) -> dict:
    # Coverage must be exact both ways: a page without a human role, or a labelled page routing never saw, makes every count wrong.
    if not routed:
        raise ValueError("the routing pass has no pages: nothing was scored")
    if unlabelled := sorted(set(routed) - set(roles)):
        raise ValueError(f"{len(unlabelled)} routed pages have no human role, first {unlabelled[0]}")
    if unrouted := sorted(set(roles) - set(routed)):
        raise ValueError(f"{len(unrouted)} labelled pages are missing from the routing pass, first {unrouted[0]}")

    def block(keys: list[tuple[str, int]]) -> dict:
        confusion = {h: dict.fromkeys(ROUTER_ROLES, 0) for h in HUMAN_ROLES}
        skips = Counter()
        for k in keys:
            confusion[roles[k]][routed[k].classification] += 1
            if routed[k].skip_candidate:
                skips[roles[k]] += 1
        attachments = sum(1 for k in keys if roles[k] == "attachment")
        return {
            "documents": len({d for d, _ in keys}),
            "pages": len(keys),
            "confusion_human_x_router": confusion,
            "skip_candidates_by_human_role": {h: skips[h] for h in HUMAN_ROLES},
            "missed_bill_pages": sum(skips[h] for h in MUST_READ),
            "attachments_skippable": skips["attachment"],
            "attachments": attachments,
            "attachment_skip_rate": round(skips["attachment"] / attachments, 3) if attachments else None,
            # Read, not skipped, but routing called them the bill itself: extra reads, and a second record if the reader agrees.
            "attachments_seen_as_awb": confusion["attachment"]["awb"],
        }

    keys = sorted(roles)
    report = {"all": block(keys)}
    if kinds:
        docs = {d for d, _ in keys}
        if missing := sorted(docs - set(kinds)):
            raise ValueError(f"no input kind for documents {missing}")
        # A document absent from both routing and labels passes the page check above; only the manifest can show it.
        if absent := sorted(set(kinds) - docs):
            raise ValueError(f"manifest documents with no routed or labelled page: {absent}")
        for kind in sorted(set(kinds.values())):
            report[kind] = block([k for k in keys if kinds[k[0]] == kind])
    report["missed_pages"] = [{"doc_id": d, "page_index": i, "human_role": roles[(d, i)]}
                              for d, i in keys if routed[(d, i)].skip_candidate and roles[(d, i)] in MUST_READ]
    report["skipping_safe"] = not report["missed_pages"]
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("routing", type=Path)
    ap.add_argument("roles", type=Path)
    ap.add_argument("--manifest", type=Path, help="manifest.json with doc_id and kind, for digital/scan blocks")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    try:
        kinds = None
        if args.manifest:
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
            kinds = {_doc_key(m["doc_id"]): m["kind"] for m in manifest}
        report = score(load_roles(args.roles), load_routing(args.routing), kinds)
        text = json.dumps(report, indent=1)
        print(text)
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # An uncaught error would exit 1, the same code as a missed bill.
        print(f"cannot score ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 2
    return 0 if report["skipping_safe"] else 1  # 1: at least one bill page would have been skipped


if __name__ == "__main__":
    sys.exit(main())
