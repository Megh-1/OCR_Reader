"""
Version 1 of the integration API for the client's own application: submit one AWB, poll its status, fetch its JSON.

A thin layer over what the review app already uses, so there is one pipeline and one output schema:

  POST /api/v1/awbs                  a batch of one document: same queue, worker, retries and audit as POST /documents/batch
  GET  /api/v1/awbs/{awb_id}         its status: processing, failed, awaiting_review or completed (schemas/client_api.py)
  GET  /api/v1/awbs/{awb_id}/result  the strict export of GET /documents/batch/{id}/export, the same schema unchanged

The awb_id is the id of that one-document batch. Access is the existing gate: rules in auth.RULES, API keys with scopes,
and a client sees only what it uploaded. The routes answer 404 unless INTEGRATION_API_ENABLED=1, so a deployment exposes
them only on purpose. Not here yet: idempotency (a resubmitted file is a second AWB) and webhooks (the client polls).
"""

from __future__ import annotations

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.db import SessionLocal
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.extraction_result import ExtractionResultRecord
from app.modules.auth import Principal, caller
from app.modules.batch import enqueue_uploads, read_uploads
from app.modules.export import build_export, field_status
from app.schemas.client_api import (
    AwbReviewSummary,
    AwbStatus,
    AwbStatusResponse,
    AwbSubmitResponse,
)

PREFIX = "/api/v1"
PENDING = ("queued", "processing", "retrying")
STATUS_HEADER = "X-AWB-Status"


def _enabled() -> None:
    """Closed unless the deployment opts in: 404, as if the routes did not exist."""
    if not config.INTEGRATION_API_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(prefix=PREFIX, dependencies=[Depends(_enabled)])


def _urls(awb_id: str) -> tuple[str, str]:
    return f"{PREFIX}/awbs/{awb_id}", f"{PREFIX}/awbs/{awb_id}/result"


def _load(
    session: Session, awb_id: str, principal: Principal
) -> tuple[BatchRecord, BatchDocumentRecord]:
    """The AWB's batch and its one document. 404 for an unknown id, another client's AWB, or a multi-document batch (not an AWB)."""
    batch = session.get(BatchRecord, awb_id)
    if batch is not None and principal.may_see(batch.owner):
        docs = session.scalars(
            select(BatchDocumentRecord)
            .where(BatchDocumentRecord.batch_id == awb_id)
            .limit(2)
        ).all()
        if len(docs) == 1:
            return batch, docs[0]
    raise HTTPException(
        status_code=404,
        detail={"reason_code": "not_found", "message": f"No AWB found for id {awb_id}"},
    )


def _review(session: Session, doc: BatchDocumentRecord) -> AwbReviewSummary:
    """Field provenance by the export's own rule (export.field_status), so the status never disagrees with the strict result."""
    pages = (doc.result or {}).get("pages", [])
    ids = [p["extraction_result_id"] for p in pages if p.get("extraction_result_id")]
    stored = (
        session.scalars(
            select(ExtractionResultRecord.fields).where(
                ExtractionResultRecord.id.in_(ids)
            )
        ).all()
        if ids
        else []
    )
    statuses = [field_status(f) for fields in stored for f in fields.values()]
    unverified = statuses.count("unverified")
    return AwbReviewSummary(
        fields=len(statuses),
        settled=len(statuses) - unverified,
        awaiting_review=unverified,
        unrecognised_pages=len(pages) - len(stored),
    )


def _status(doc: BatchDocumentRecord, review: AwbReviewSummary | None) -> AwbStatus:
    if doc.status in PENDING:
        return "processing"
    if doc.status == "failed" or review is None:
        return "failed"
    return (
        "awaiting_review"
        if review.awaiting_review or review.unrecognised_pages
        else "completed"
    )


@router.post("/awbs", response_model=AwbSubmitResponse, status_code=202)
def submit_awb(
    file: UploadFile = File(...),
    type_hint: str | None = Form(None),
    principal: Principal = Depends(caller),
) -> AwbSubmitResponse:
    """
    Accepts one AWB (PDF or image) and queues it; nothing is read before this returns.
    type_hint is optional and narrows template matching, as on the batch route. 422 if oversized, 503 if the queue is down.
    """
    awb_id = enqueue_uploads(
        read_uploads([file]),
        type_hint=type_hint,
        principal=principal,
        route=f"{PREFIX}/awbs",
    )
    status_url, result_url = _urls(awb_id)
    return AwbSubmitResponse(
        awb_id=awb_id, status="processing", status_url=status_url, result_url=result_url
    )


@router.get("/awbs/{awb_id}", response_model=AwbStatusResponse)
def awb_status(
    awb_id: str, principal: Principal = Depends(caller)
) -> AwbStatusResponse:
    with SessionLocal() as session:
        batch, doc = _load(session, awb_id, principal)
        review = _review(session, doc) if doc.status == "completed" else None
        status = _status(doc, review)
        partial = doc.result or {}
        return AwbStatusResponse(
            awb_id=awb_id,
            filename=doc.filename,
            status=status,
            processing_status=doc.status,
            attempts=doc.attempts,
            error=doc.error,
            pages_done=len(partial.get("pages", [])),
            page_count=partial.get("page_count"),
            review=review,
            created_at=batch.created_at,
            started_at=doc.started_at,
            finished_at=doc.finished_at,
            result_url=_urls(awb_id)[1]
            if status in ("awaiting_review", "completed")
            else None,
        )


@router.get("/awbs/{awb_id}/result")
def awb_result(
    awb_id: str,
    response: Response,
    strict: bool = Query(True),
    principal: Principal = Depends(caller),
) -> dict:
    """
    The structured JSON, in exactly the schema of the batch export, for an AWB that is awaiting_review or completed;
    the X-AWB-Status header says which. While awaiting review, strict mode emits unsettled values as null with the
    read beside them as `suggested`. 409 while processing, 422 if reading failed (the status carries the error).
    """
    with SessionLocal() as session:
        _, doc = _load(session, awb_id, principal)
        if doc.status in PENDING:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "not_ready",
                    "status": "processing",
                    "message": f"the AWB is still being read; poll {_urls(awb_id)[0]}",
                },
            )
        if doc.status == "failed":
            raise HTTPException(
                status_code=422,
                detail={
                    "reason_code": "processing_failed",
                    "status": "failed",
                    "message": doc.error or "processing failed",
                },
            )
        response.headers[STATUS_HEADER] = _status(doc, _review(session, doc))
        return build_export(session, awb_id, [doc], strict, principal)
