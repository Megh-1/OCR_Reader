"""
Module 3 (backend half) + the minimal slice of Module 4 it depends on.

Module 3's job here is just persistence: validate an incoming template
config and save it. Module 4's job is being "the library of everything the
system currently knows how to read" - modeled here as the read-side queries
(current max version) that persistence needs. Anchor marking / the canvas UI
is not part of this file.

Write-once, by construction: create_template_version() always INSERTs a new
row, and nothing here edits or deletes template content - past extractions
stay reproducible against the exact template version that produced them.

The one exception is set_template_archived(), which flips a lifecycle flag on
the row and never touches `config`. It exists because "append-only" rules out
deleting a retired template but not retiring it.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import SessionLocal, get_session
from app.modules import audit
from app.modules.auth import Principal, caller
from app.models.extraction_result import ExtractionResultRecord
from app.models.template import TemplateRecord
from app.modules.checks import evaluate_checks, suggest_checks
from app.schemas.template import TemplateCheck, TemplateIn, TemplateOut

router = APIRouter()


def _latest_row(session: Session, doc_type: str) -> Optional[TemplateRecord]:
    """The highest-version row for doc_type, or None if it has no rows at all.

    Shared by the write path (create_template_version) and the read path
    (get_latest_template) so there is exactly one "what's the latest
    version" query in this module, not two that could quietly drift apart.
    """
    return session.execute(
        select(TemplateRecord).where(TemplateRecord.doc_type == doc_type).order_by(TemplateRecord.version.desc()).limit(1)
    ).scalar_one_or_none()


def _content(payload: TemplateIn) -> dict:
    """What a version says, without its bookkeeping (template_id, version, created_at)."""
    return {
        "anchors": [a.model_dump(mode="json") for a in payload.anchors],
        "fields": [f.model_dump(mode="json") for f in payload.fields],
        "checks": [c.model_dump(mode="json") for c in payload.checks],
        "hints": payload.hints.model_dump(
            mode="json", exclude=set() if payload.hints.sample_layout else {"sample_layout", "sample_aspect_ratio"}
        ),
        "landmarks": [m.model_dump(mode="json") for m in payload.landmarks],
    }


def latest_matching_version(session: Session, payload: TemplateIn) -> Optional[int]:
    """The latest version of payload.template_id if it already says exactly what payload says, else None.

    Only the latest counts: re-saving an older definition is a real change back and gets a new version.
    """
    latest = _latest_row(session, payload.template_id)
    if latest is None:
        return None
    content = _content(payload)
    return latest.version if {key: latest.config.get(key) for key in content} == content else None


def create_template_version(session: Session, payload: TemplateIn, actor: str = audit.SYSTEM) -> TemplateOut:
    """
    Validates and inserts a new template version. Concurrency safety: an
    advisory lock keyed on doc_type is held for the rest of this DB
    transaction, so two concurrent saves for the same new doc_type are
    serialized at the database level instead of racing to compute the same
    "next version" - the second save simply waits, then sees the first
    save's row and correctly computes version+1. The lock is transaction-
    scoped (pg_advisory_xact_lock) and releases automatically on commit.
    """
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:doc_type))"), {"doc_type": payload.template_id})

    latest = _latest_row(session, payload.template_id)
    if latest:
        previous = latest.config.get("hints") or {}
        old_layout = previous.get("sample_layout")
        new_layout = payload.hints.sample_layout
        # Boxes are stored in the sample's frame, so a version may not move to another frame. Opting a full-page
        # template into the shape check (None -> "full") keeps the frame; dropping the check once on is refused too.
        if old_layout != new_layout and (old_layout or new_layout not in (None, "full")):
            if new_layout is None:
                detail = (f"This template checks its {old_layout} sample layout; keep it, or use a separate template "
                          "name for standard anchor matching")
            else:
                detail = "Use a separate template name for a different sample layout"
            raise HTTPException(status_code=422, detail=detail)
    next_version = latest.version + 1 if latest else 1
    created_at = date.today()

    config = {
        "template_id": payload.template_id,
        "version": next_version,
        **_content(payload),
        "created_at": created_at.isoformat(),
    }

    record = TemplateRecord(
        doc_type=payload.template_id,
        version=next_version,
        config=config,
        created_at=created_at,
    )
    session.add(record)
    audit.record(session, "admin.template_saved", actor, template_id=payload.template_id, version=next_version)
    session.commit()

    return TemplateOut(**config)


@router.post("/templates", response_model=TemplateOut, status_code=201)
def post_template(payload: TemplateIn, session: Session = Depends(get_session), principal: Principal = Depends(caller)) -> TemplateOut:
    return create_template_version(session, payload, actor=principal.owner)


# --- Module 4: read/query access layer -------------------------------------
#
# Read-only. Modules 5 and 6 import these functions directly and call them
# as plain Python - they are not routed through HTTP, so each one manages
# its own short-lived session rather than taking one as a parameter. The
# three GET endpoints below exist only for manual inspection/testing.


def get_latest_template(doc_type: str) -> Optional[TemplateOut]:
    """The highest-version template for doc_type, or None if doc_type has
    never been saved. None (not an exception, not an empty-but-truthy
    object) is the signal Module 5 depends on to refuse an unknown type."""
    with SessionLocal() as session:
        row = _latest_row(session, doc_type)
        return TemplateOut(**row.config) if row else None


def get_template_version(doc_type: str, version: int) -> Optional[TemplateOut]:
    """Exactly the requested version, even when a newer one exists for the
    same doc_type - never silently falls back to latest. Returns None if
    that exact (doc_type, version) pair doesn't exist."""
    with SessionLocal() as session:
        row = session.execute(
            select(TemplateRecord).where(
                TemplateRecord.doc_type == doc_type,
                TemplateRecord.version == version,
            )
        ).scalar_one_or_none()
        return TemplateOut(**row.config) if row else None


def list_known_doc_types() -> list[str]:
    """Every doc_type currently in use - one entry each, regardless of how
    many versions it has saved. This is what Module 5 scans when no type_hint
    is given, so a retired (archived) doc_type must not appear here: every
    template in the scan costs anchor OCR and is another chance of a spurious
    match.

    A doc_type is archived when its LATEST version is, so saving a new
    version un-archives it. Archived versions stay reachable through
    get_template_version, which past extractions depend on."""
    with SessionLocal() as session:
        latest_per_type = session.execute(
            select(TemplateRecord.doc_type, TemplateRecord.is_archived)
            .distinct(TemplateRecord.doc_type)
            .order_by(TemplateRecord.doc_type, TemplateRecord.version.desc())
        ).all()
        return [doc_type for doc_type, is_archived in latest_per_type if not is_archived]


def set_template_archived(doc_type: str, archived: bool) -> int:
    """Archives (or restores) every version of `doc_type`. Returns the number
    of rows changed.

    Touches only the is_archived flag - never `config` - so the append-only
    guarantee about template content still holds. Note that a `type_hint`
    naming an archived type still resolves: archiving removes it from the
    no-hint scan, it does not make the template unreadable."""
    with SessionLocal() as session:
        rows = session.execute(select(TemplateRecord).where(TemplateRecord.doc_type == doc_type)).scalars().all()
        changed = 0
        for row in rows:
            if row.is_archived != archived:
                row.is_archived = archived
                changed += 1
        if changed:
            audit.record(session, "admin.template_archived" if archived else "admin.template_restored", audit.SYSTEM, template_id=doc_type, versions=changed)
        session.commit()
        return changed


@router.get("/templates", response_model=list[str])
def list_templates() -> list[str]:
    return list_known_doc_types()


@router.get("/templates/{doc_type}", response_model=TemplateOut)
def get_template(doc_type: str) -> TemplateOut:
    result = get_latest_template(doc_type)
    if result is None:
        raise HTTPException(status_code=404, detail=f"No template found for doc_type '{doc_type}'")
    return result


class TemplateVersionSummary(BaseModel):
    version: int
    created_at: date
    is_archived: bool
    anchor_count: int
    field_count: int


def list_template_versions(doc_type: str) -> list[TemplateVersionSummary]:
    """Every version of doc_type, newest first - the append-only history, archived ones included."""
    with SessionLocal() as session:
        rows = session.execute(
            select(TemplateRecord).where(TemplateRecord.doc_type == doc_type).order_by(TemplateRecord.version.desc())
        ).scalars().all()
        return [
            TemplateVersionSummary(
                version=row.version, created_at=row.created_at, is_archived=row.is_archived,
                anchor_count=len(row.config.get("anchors", [])), field_count=len(row.config.get("fields", [])),
            )
            for row in rows
        ]


@router.get("/templates/{doc_type}/versions", response_model=list[TemplateVersionSummary])
def get_template_versions(doc_type: str) -> list[TemplateVersionSummary]:
    versions = list_template_versions(doc_type)
    if not versions:
        raise HTTPException(status_code=404, detail=f"No template found for doc_type '{doc_type}'")
    return versions


@router.get("/templates/{doc_type}/versions/{version}", response_model=TemplateOut)
def get_template_by_version(doc_type: str, version: int) -> TemplateOut:
    result = get_template_version(doc_type, version)
    if result is None:
        raise HTTPException(status_code=404, detail=f"No version {version} found for doc_type '{doc_type}'")
    return result


class SuggestChecksRequest(BaseModel):
    template_id: str
    result_ids: Optional[list[int]] = None  # default: this template's most recent results
    limit: int = 40


@router.post("/templates/suggest-checks")
def suggest_template_checks(body: SuggestChecksRequest) -> dict:
    """
    Proposes cross-field rules (product, sum, equal, currency code) that held on EVERY processed document of
    this template where the fields could be read. Only values Module 7 did not reject are used. Nothing is
    saved: the designer shows each proposal with the number of documents it held on, and a person adds it.
    """
    if body.result_ids:
        with SessionLocal() as session:
            rows = session.scalars(select(ExtractionResultRecord).where(ExtractionResultRecord.template_id == body.template_id)
                                   .where(ExtractionResultRecord.id.in_(body.result_ids))).all()
        documents = [{fid: str(f.get("value", "")) for fid, f in r.fields.items() if not f.get("needs_review") and f.get("approval_tier") != "review"} for r in rows]
    else:
        documents = [values for _, values in _recent_values(body.template_id, body.limit, trusted_only=True)]
    return {"documents": len(documents), "suggestions": suggest_checks(documents) if len(documents) >= 2 else []}


class CheckTestRequest(BaseModel):
    template_id: str
    check: TemplateCheck
    limit: int = 40


def _recent_values(template_id: str, limit: int, trusted_only: bool) -> list[tuple[int, dict[str, str]]]:
    with SessionLocal() as session:
        rows = session.scalars(
            select(ExtractionResultRecord).where(ExtractionResultRecord.template_id == template_id)
            .order_by(ExtractionResultRecord.id.desc()).limit(max(1, min(limit, 100)))
        ).all()
    out = []
    for row in rows:
        out.append((row.id, {
            fid: str(f.get("value", "")) for fid, f in row.fields.items()
            if not trusted_only or (not f.get("needs_review") and f.get("approval_tier") != "review")
        }))
    return out


@router.post("/templates/test-check")
def test_template_check(body: CheckTestRequest) -> dict:
    """Runs ONE rule over this template's recent results and says how it did (passed / failed / skipped), with
    examples of the failures, so a person can see what a rule would do before adding it. Reads every value as stored."""
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    failures = []
    for result_id, values in _recent_values(body.template_id, body.limit, trusted_only=False):
        outcome = evaluate_checks([body.check], values)[0]
        counts[outcome.status] += 1
        if outcome.status == "failed" and len(failures) < 5:
            failures.append({"result_id": result_id, "detail": outcome.detail})
    return {"documents": sum(counts.values()), **counts, "failures": failures}


class _PreviewField(BaseModel):
    id: str
    label: str = ""
    bbox: list[float]
    multiline: bool = False
    aliases: Optional[list[str]] = None  # None: the document type's, else the label


@router.post("/templates/test-assign")
async def test_template_assign(file: UploadFile = File(...), fields: str = Form(...), base_schema: str = Form("air_waybill")) -> dict:
    """The template scan (app/modules/box_assign.py) of the boxes being drawn, run on the sample page they are drawn on, so the designer can
    show what each box would read, where it grows past its box and which words two boxes both reach - before anything is saved. `fields`
    is a JSON list of {id, label, bbox (fractions of the sample image), multiline}. Nothing is stored."""
    import json as _json

    from app import config as _config
    from app.modules import box_assign, page_layer
    from app.schemas import document_types
    from app.schemas.template import TemplateField, complete_fields

    data = await file.read(_config.MAX_UPLOAD_BYTES + 1)
    if len(data) > _config.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="the sample image is larger than the upload limit")
    try:
        drawn = [_PreviewField(**f) for f in _json.loads(fields)]
        template_fields = complete_fields(
            [TemplateField(id=f.id, label=f.label or f.id, bbox=tuple(f.bbox), data_type="string", confidence_floor=0.6, multiline=f.multiline,
                           **({"aliases": f.aliases} if f.aliases is not None else {})) for f in drawn],
            base_schema)
    except Exception as exc:  # noqa: BLE001 - a malformed request is the caller's to fix
        raise HTTPException(status_code=422, detail=f"fields: {exc}") from exc
    try:
        layer = page_layer.build(data, None)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="the sample could not be read as an image") from exc
    assignments = box_assign.assign(layer, template_fields, document_type=document_types.get(base_schema))
    out = {}
    for fid, a in assignments.items():
        x0, y0, x1, y1 = a.drawn_box
        out[fid] = {
            "value": a.value, "flags": sorted(a.flags), "drawn_box": list(a.drawn_box), "grown_box": list(a.grown_box) if a.grown_box else None,
            "words": [{"box": list(b), "overflow": not (x0 <= (b[0] + b[2]) / 2 <= x1 and y0 <= (b[1] + b[3]) / 2 <= y1)} for b in a.word_boxes],
            "contested": [list(b) for b in a.contested_boxes],
        }
    return {"source": layer.source, "fields": out}
