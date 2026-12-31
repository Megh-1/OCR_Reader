"""
Module 9, the part that keeps the queue short without lowering accuracy.

Three things, all built on the queue rows Module 9 already writes:

* groups: pending entries gathered so one look settles many - the same value read in the same field on many
  documents ("value"), or every pending field of one document ("document").
* bulk accept: confirm many spot checks at once. The SERVER decides what may be bulk-accepted (only a spot check
  with a value in it - never something Module 7 rejected, never "nothing found" - and only when the page can show
  where the value is: app/modules/evidence.py), and it holds a random sample of every bulk accept back for an
  individual look, so what was accepted unseen is also measured. Bulk correction needs the same evidence.
* evidence: of the values a person checked one at a time, how many were right, and the exact upper bound on the
  machine's true error rate. This is what has to be shown before a field is trusted without a person.
"""

from __future__ import annotations

import math
import random
import re
from collections import defaultdict
from types import SimpleNamespace
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

import app.config as config
from app.db import SessionLocal
from app.modules import audit
from app.modules.auth import Principal, caller
from app.models.extraction_result import ExtractionResultRecord
from app.models.review_queue import ReviewQueueRecord
from app.modules import trust
from app.modules.evidence import evidence_for
from app.modules.review_queue import VALUE_ENTRY_TYPES, ReviewEntryNotFoundError, apply_confirmed_value, batch_scope, lock_results, reader_by_result
from app.modules.template_store import get_template_version
from app.schemas.review_queue import FieldReviewPayload, SpotCheckPayload
from app.utils.stats import clean_checks_needed, clopper_pearson_upper

router = APIRouter()

# "unconfirmed" is left out: a value not tied to the page or to its field is looked at on its own.
BULK_ELIGIBLE_WHY = (*trust.TRUSTABLE_WHY, "needs_second_reader")
MIN_AUDIT_FRACTION = 0.05  # a bulk accept always leaves at least this share (and at least one entry) for a person
DEFAULT_AUDIT_FRACTION = 0.10


def _norm(value: str) -> str:
    return " ".join(value.split())


def bulk_refusal(row: Optional[ReviewQueueRecord]) -> Optional[str]:
    """Why this row may not be bulk-accepted, or None when it may."""
    if row is None:
        return "not_found"
    if row.status != "pending":
        return "not_pending"
    if row.entry_type != "spot_check":
        return "not_a_spot_check"  # field_review: Module 7 rejected it, so a person has to look at (or fix) the value
    payload = SpotCheckPayload.model_validate(row.payload)
    if payload.audit:
        return "audit_sample"  # held back from an earlier bulk accept precisely so a person checks it; never re-bulked
    if payload.why not in BULK_ELIGIBLE_WHY:
        return f"needs_a_look:{payload.why}"
    if not payload.original_value.strip():
        return "empty_value"
    return None


def evidence_refusals(session, rows) -> dict[int, str]:
    """row id -> "evidence_<status>" for every value row whose place on the page cannot be shown reliably. Such a value is resolved one at a time."""
    pairs = {r.id: (r.payload["extraction_result_id"], r.payload["field_id"]) for r in rows}
    found = evidence_for(session, pairs.values())
    return {i: f"evidence_{found[pair]['status']}" for i, pair in pairs.items() if not found[pair]["reliable"]}


def _lock_entries(session, ids: list[int], refusal) -> dict[int, ReviewQueueRecord]:
    """The rows again, locked and re-read, and refused again: someone may have saved one since it was checked. Only after
    evidence_refusals, which may commit (it caches a page's words) and so would drop the locks."""
    stmt = (select(ReviewQueueRecord).where(ReviewQueueRecord.id.in_(ids)).order_by(ReviewQueueRecord.id)
            .with_for_update().execution_options(populate_existing=True))
    rows = {r.id: r for r in session.execute(stmt).scalars()}
    refused = {i: reason for i in ids if (reason := refusal(rows.get(i))) is not None}
    if refused:
        raise BulkRefusedError(refused)
    lock_results(session, {r.payload["extraction_result_id"] for r in rows.values()})
    return rows


class BulkRefusedError(Exception):
    def __init__(self, refused: dict[int, str]):
        super().__init__(f"{len(refused)} entries cannot be bulk-accepted")
        self.refused = refused


class BulkAcceptRequest(BaseModel):
    entry_ids: list[int] = Field(min_length=1, max_length=2000)
    audit_fraction: float = Field(default=DEFAULT_AUDIT_FRACTION, ge=MIN_AUDIT_FRACTION, le=0.5)


def bulk_accept(
    entry_ids: list[int], audit_fraction: float = DEFAULT_AUDIT_FRACTION, rng: Optional[random.Random] = None, actor: str = audit.SYSTEM,
) -> dict:
    ids = list(dict.fromkeys(entry_ids))
    rng = rng or random.Random()
    with SessionLocal() as session:
        rows = {r.id: r for r in session.execute(select(ReviewQueueRecord).where(ReviewQueueRecord.id.in_(ids))).scalars()}
        refused = {i: reason for i in ids if (reason := bulk_refusal(rows.get(i))) is not None}
        refused |= evidence_refusals(session, [rows[i] for i in ids if i not in refused])
        if refused:
            raise BulkRefusedError(refused)  # all or nothing: no partial bulk accept
        rows = _lock_entries(session, ids, bulk_refusal)

        held = set(rng.sample(ids, max(1, math.ceil(audit_fraction * len(ids))))) if len(ids) >= 2 else set()
        for i in ids:
            row = rows[i]
            if i in held:
                row.payload = {**row.payload, "audit": True}
            else:
                apply_confirmed_value(session, row, SpotCheckPayload.model_validate(row.payload).original_value, via="bulk", actor=actor)
        session.commit()
    return {"accepted": [i for i in ids if i not in held], "held_for_audit": sorted(held)}


@router.post("/review/bulk")
def post_bulk_accept(body: BulkAcceptRequest, principal: Principal = Depends(caller)) -> dict:
    try:
        return bulk_accept(body.entry_ids, body.audit_fraction, actor=principal.owner)
    except BulkRefusedError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc), "refused": {str(k): v for k, v in exc.refused.items()}})


# ---------------------------------------------------------------------------------------------------------
# correct a whole group at once


def correct_refusal(row: Optional[ReviewQueueRecord]) -> Optional[str]:
    """Why this row may not be corrected in bulk, or None. Unlike accepting, a correction is a person's own input, so a
    value Module 7 rejected is allowed - a repeated wrong read is exactly what one correction should fix."""
    if row is None:
        return "not_found"
    if row.status != "pending":
        return "not_pending"
    if row.entry_type not in VALUE_ENTRY_TYPES:
        return "not_a_value_entry"
    if row.payload.get("audit"):
        return "audit_sample"
    return None


class BulkCorrectRequest(BaseModel):
    entry_ids: list[int] = Field(min_length=2, max_length=2000)
    corrected_value: str = Field(min_length=1)
    audit_fraction: float = Field(default=DEFAULT_AUDIT_FRACTION, ge=MIN_AUDIT_FRACTION, le=0.5)


def bulk_correct(
    entry_ids: list[int], corrected_value: str, audit_fraction: float = DEFAULT_AUDIT_FRACTION, rng: Optional[random.Random] = None,
    actor: str = audit.SYSTEM,
) -> dict:
    """One typed value written to every entry of a group, bar a random sample held back for a person to look at alone.
    All or nothing. Every entry must be the same field of the same template version, and the value must satisfy that
    field's own format rule (the rule Module 7 would apply), so a typo cannot be fanned out over a whole group."""
    ids = list(dict.fromkeys(entry_ids))
    rng = rng or random.Random()
    value = corrected_value.strip()
    if not value:
        raise BulkRefusedError({i: "empty_value" for i in ids})
    with SessionLocal() as session:
        rows = {r.id: r for r in session.execute(select(ReviewQueueRecord).where(ReviewQueueRecord.id.in_(ids))).scalars()}
        refused = {i: reason for i in ids if (reason := correct_refusal(rows.get(i))) is not None}
        refused |= evidence_refusals(session, [rows[i] for i in ids if i not in refused])
        if refused:
            raise BulkRefusedError(refused)
        result_of = {i: rows[i].payload["extraction_result_id"] for i in ids}
        results = _results_by_id(session, set(result_of.values()))
        if any(rid not in results for rid in result_of.values()):
            raise BulkRefusedError({i: "result_missing" for i in ids})
        kinds = {(results[result_of[i]].template_id, results[result_of[i]].template_version, rows[i].payload["field_id"]) for i in ids}
        if len(kinds) != 1:
            raise BulkRefusedError({i: "not_one_field_of_one_template" for i in ids})
        ((template_id, version, field_id),) = kinds
        template = get_template_version(template_id, version)
        field = next((f for f in template.fields if f.id == field_id), None) if template is not None else None
        if field is not None and field.validation_regex and not re.fullmatch(field.validation_regex, value):
            raise BulkRefusedError({i: "format_invalid" for i in ids})
        rows = _lock_entries(session, ids, correct_refusal)

        held = set(rng.sample(ids, max(1, math.ceil(audit_fraction * len(ids))))) if len(ids) >= 2 else set()
        for i in ids:
            if i in held:
                rows[i].payload = {**rows[i].payload, "audit": True}
            else:
                apply_confirmed_value(session, rows[i], value, via="bulk", actor=actor)
        session.commit()
    return {"corrected": [i for i in ids if i not in held], "held_for_audit": sorted(held), "value": value}


@router.post("/review/bulk-correct")
def post_bulk_correct(body: BulkCorrectRequest, principal: Principal = Depends(caller)) -> dict:
    try:
        return bulk_correct(body.entry_ids, body.corrected_value, body.audit_fraction, actor=principal.owner)
    except BulkRefusedError as exc:
        raise HTTPException(status_code=422, detail={"message": str(exc), "refused": {str(k): v for k, v in exc.refused.items()}})


# ---------------------------------------------------------------------------------------------------------
# accept what two independent readers agree on


def agreed_rows(session, batch_id: Optional[str] = None) -> list[ReviewQueueRecord]:
    """Pending spot checks the vision model read AND an independent check backed (config.VLM_GATED_CONFIDENCE is the
    mark of that: a word reader agreed or an arithmetic fact held, and the format passed). Only what bulk accept could
    take anyway - never a value Module 7 rejected, a blank or an audit sample."""
    rows = [r for r in _pending_value_rows(session) if bulk_refusal(r) is None]
    if batch_id is not None:
        scope = batch_scope(session, batch_id)
        rows = [r for r in rows if scope.holds(r.entry_type, r.id, r.payload)]
    legacy = reader_by_result(session) if any(r.payload.get("reader") is None for r in rows) else {}
    agreed = [
        r for r in rows
        if (r.payload.get("reader") or legacy.get(r.payload["extraction_result_id"])) == "vlm"
        and r.payload["confidence"] >= config.VLM_GATED_CONFIDENCE
    ]
    unshowable = evidence_refusals(session, agreed)
    return [r for r in agreed if r.id not in unshowable]


@router.get("/review/agreed")
def review_agreed(batch_id: Optional[str] = None) -> dict:
    with SessionLocal() as session:
        try:
            rows = agreed_rows(session, batch_id)
        except ReviewEntryNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    by_field: dict[str, int] = defaultdict(int)
    for r in rows:
        by_field[r.payload["field_id"]] += 1
    return {"count": len(rows), "by_field": dict(sorted(by_field.items(), key=lambda kv: -kv[1]))}


class AcceptAgreedRequest(BaseModel):
    batch_id: Optional[str] = None
    audit_fraction: float = Field(default=DEFAULT_AUDIT_FRACTION, ge=MIN_AUDIT_FRACTION, le=0.5)


@router.post("/review/accept-agreed")
def post_accept_agreed(body: AcceptAgreedRequest, principal: Principal = Depends(caller)) -> dict:
    """The server picks the entries (the client cannot widen the set), then runs the ordinary bulk accept, audit sample
    included. Resolutions are `bulk`, so none of it counts as evidence for trusting a field."""
    with SessionLocal() as session:
        try:
            ids = [r.id for r in agreed_rows(session, body.batch_id)]
        except ReviewEntryNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    if not ids:
        return {"accepted": [], "held_for_audit": []}
    try:
        return bulk_accept(ids, body.audit_fraction, actor=principal.owner)
    except BulkRefusedError as exc:  # the server chose these, so a refusal means they changed in between
        raise HTTPException(status_code=409, detail={"message": f"The queue changed, nothing was accepted: {exc}", "refused": {str(k): v for k, v in exc.refused.items()}})


# ---------------------------------------------------------------------------------------------------------
# groups


def _pending_value_rows(session) -> list[ReviewQueueRecord]:
    stmt = select(ReviewQueueRecord).where(ReviewQueueRecord.status == "pending", ReviewQueueRecord.entry_type.in_(VALUE_ENTRY_TYPES))
    return list(session.execute(stmt).scalars())


def _results_by_id(session, ids: set[int]) -> dict[int, SimpleNamespace]:
    """id -> (template_id, template_version). Only those columns: a row's page image is hundreds of KB."""
    if not ids:
        return {}
    stmt = select(ExtractionResultRecord.id, ExtractionResultRecord.template_id, ExtractionResultRecord.template_version).where(
        ExtractionResultRecord.id.in_(ids)
    )
    return {row.id: SimpleNamespace(template_id=row.template_id, template_version=row.template_version) for row in session.execute(stmt)}


def _value_groups(rows, results, include_rejected: bool = False) -> list[dict]:
    """Same value, same field, 2+ documents. By default only what may be bulk-accepted; with `include_rejected`, values
    Module 7 rejected too (each group says whether it can be accepted, `accept_ok`; it can always be corrected)."""
    buckets: dict[tuple, list] = defaultdict(list)
    for r in rows:
        if include_rejected:
            if correct_refusal(r) is not None:
                continue
            p = (FieldReviewPayload if r.entry_type == "field_review" else SpotCheckPayload).model_validate(r.payload)
        else:
            if bulk_refusal(r) is not None:
                continue
            p = SpotCheckPayload.model_validate(r.payload)
        res = results.get(p.extraction_result_id)
        if res is None:
            continue
        buckets[(res.template_id, res.template_version, p.field_id, _norm(p.original_value))].append((r, p))
    groups = []
    for (template_id, version, field_id, value), members in buckets.items():
        if len(members) < 2:
            continue  # one is not a group
        members.sort(key=lambda m: m[0].id)
        groups.append(
            {
                "kind": "value",
                "template_id": template_id,
                "template_version": version,
                "field_id": field_id,
                "value": value,
                "count": len(members),
                "min_confidence": min(p.confidence or 0 for _, p in members),
                "accept_ok": all(bulk_refusal(r) is None for r, _ in members),
                "entry_ids": [r.id for r, _ in members],
                "result_ids": [p.extraction_result_id for _, p in members],
                "entries": [{"id": r.id, "result_id": p.extraction_result_id, "bulk_ok": bulk_refusal(r) is None} for r, p in members],
            }
        )
    groups.sort(key=lambda g: (-g["count"], g["template_id"], g["field_id"], g["value"]))
    return groups


def _entry_view(r, payload) -> dict:
    return {
        "id": r.id,
        "result_id": payload.extraction_result_id,
        "entry_type": r.entry_type,
        "value": payload.original_value,
        "confidence": payload.confidence,
        "reasons": getattr(payload, "reasons", []),
        "why": getattr(payload, "why", None),
        "reader": getattr(payload, "reader", None),
        "audit": getattr(payload, "audit", False),
        "bulk_ok": bulk_refusal(r) is None,
    }


def _field_groups(rows, results) -> list[dict]:
    """Every pending value of one field of one template version, across documents: the column a reviewer can scan
    in one go (same crop, same kind of value), the cheapest way for a person to look at many values."""
    buckets: dict[tuple, list] = defaultdict(list)
    for r in rows:
        if r.entry_type not in VALUE_ENTRY_TYPES:
            continue
        payload = (FieldReviewPayload if r.entry_type == "field_review" else SpotCheckPayload).model_validate(r.payload)
        res = results.get(payload.extraction_result_id)
        if res is not None:
            buckets[(res.template_id, res.template_version, payload.field_id)].append(_entry_view(r, payload))
    groups = []
    for (template_id, version, field_id), entries in buckets.items():
        # values Module 7 rejected first (they cannot be accepted as they are), then the least confident
        entries.sort(key=lambda e: (e["entry_type"] != "field_review", e["confidence"] or 0, e["id"]))
        groups.append(
            {
                "kind": "field",
                "template_id": template_id,
                "template_version": version,
                "field_id": field_id,
                "count": len(entries),
                "needs_person": sum(1 for e in entries if not e["bulk_ok"]),
                "entries": entries,
            }
        )
    groups.sort(key=lambda g: (-g["needs_person"], -g["count"], g["template_id"], g["field_id"]))
    return groups


def _document_groups(rows, results) -> list[dict]:
    by_doc: dict[int, list] = defaultdict(list)
    for r in rows:
        by_doc[r.payload["extraction_result_id"]].append(r)
    groups = []
    for result_id, members in by_doc.items():
        res = results.get(result_id)
        if res is None:
            continue
        members.sort(key=lambda r: r.id)
        entries = []
        for r in members:
            payload = (FieldReviewPayload if r.entry_type == "field_review" else SpotCheckPayload).model_validate(r.payload)
            entries.append(
                {
                    "id": r.id,
                    "entry_type": r.entry_type,
                    "field_id": payload.field_id,
                    "original_value": payload.original_value,
                    "confidence": payload.confidence,
                    "reasons": getattr(payload, "reasons", []),
                    "why": getattr(payload, "why", None),
                    "audit": getattr(payload, "audit", False),
                    "bulk_ok": bulk_refusal(r) is None,
                }
            )
        groups.append(
            {
                "kind": "document",
                "result_id": result_id,
                "template_id": res.template_id,
                "template_version": res.template_version,
                "count": len(entries),
                "needs_person": sum(1 for e in entries if not e["bulk_ok"]),
                "entries": entries,
            }
        )
    # documents that need a person first, then the ones that are only spot checks, biggest first
    groups.sort(key=lambda g: (-g["needs_person"], -g["count"], g["result_id"]))
    return groups


def _attach_evidence(session, groups: list[dict]) -> None:
    """Adds each entry's evidence to the groups being returned; an entry without reliable evidence is not bulk_ok, and a value group holding one
    is not accept_ok. The tier-based rules are unchanged: evidence can only take eligibility away."""
    def pair(group, entry):
        return (entry.get("result_id", group.get("result_id")), entry.get("field_id", group.get("field_id")))

    found = evidence_for(session, [pair(g, e) for g in groups for e in g["entries"]])
    for g in groups:
        for e in g["entries"]:
            e["evidence"] = found[pair(g, e)]
            e["bulk_ok"] = e["bulk_ok"] and e["evidence"]["reliable"]
        if g["kind"] == "value":
            g["accept_ok"] = g["accept_ok"] and all(e["evidence"]["reliable"] for e in g["entries"])
        else:
            g["needs_person"] = sum(1 for e in g["entries"] if not e["bulk_ok"])


@router.get("/review/groups")
def review_groups(
    by: str = Query("value", pattern="^(value|document|field)$"),
    template_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    include_rejected: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    with SessionLocal() as session:
        rows = _pending_value_rows(session)
        if batch_id is not None:
            try:
                scope = batch_scope(session, batch_id)
            except ReviewEntryNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc))
            rows = [r for r in rows if scope.holds(r.entry_type, r.id, r.payload)]
        results = _results_by_id(session, {r.payload["extraction_result_id"] for r in rows})
    groups = (
        _value_groups(rows, results, include_rejected) if by == "value" else _field_groups(rows, results) if by == "field" else _document_groups(rows, results)
    )
    if template_id is not None:
        groups = [g for g in groups if g["template_id"] == template_id]
    page = groups[offset : offset + limit]
    with SessionLocal() as session:
        _attach_evidence(session, page)  # only for what is returned: a first look at an older result reads its page
    return {"by": by, "total": len(groups), "groups": page}


# ---------------------------------------------------------------------------------------------------------
# evidence


@router.get("/review/evidence")
def review_evidence(target: Optional[float] = Query(None, gt=0, lt=1), confidence: Optional[float] = Query(None, gt=0.5, lt=1)) -> dict:
    """Per template version and field: spot checks a person resolved ONE AT A TIME, how many they changed, and the
    upper bound on the machine's true error rate. Bulk accepts are left out - they were not an independent check.
    `trusted` is what audited auto-approval acts on (app/modules/trust.py)."""
    target = config.TRUST_TARGET_ERROR_RATE if target is None else target
    confidence = config.TRUST_CONFIDENCE if confidence is None else confidence
    with SessionLocal() as session:
        counts = trust.evidence_counts(session)

    needed = clean_checks_needed(target, confidence)
    fields = []
    for (template_id, version, field_id), (checked, changed) in sorted(counts.items()):
        upper = clopper_pearson_upper(changed, checked, confidence)
        fields.append(
            {
                "template_id": template_id,
                "version": version,
                "field_id": field_id,
                "checked": checked,
                "changed": changed,
                "observed_error_rate": changed / checked,
                "upper_bound": upper,
                "meets_target": upper <= target,
                "more_clean_checks_needed": max(0, needed - checked) if changed == 0 else None,
            }
        )
    return {
        "target": target,
        "confidence": confidence,
        "clean_checks_needed": needed,
        "audited_auto_approval": config.AUDITED_AUTO_APPROVAL,
        "audit_fraction": config.TRUST_AUDIT_FRACTION,
        "fields": fields,
    }
