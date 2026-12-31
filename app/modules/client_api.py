"""
Version 1 of the integration API for the client's own application: submit one AWB, poll its status, fetch its JSON.

A thin layer over what the review app already uses, so there is one pipeline and one output schema:

  POST /api/v1/awbs                  a batch of one document: same queue, worker, retries and audit as POST /documents/batch
  GET  /api/v1/awbs/{awb_id}         its status: processing, failed, awaiting_review or completed (schemas/client_api.py)
  GET  /api/v1/awbs/{awb_id}/result  the strict export of GET /documents/batch/{id}/export, the same schema unchanged

The awb_id is the id of that one-document batch. Access is the existing gate: rules in auth.RULES, API keys with scopes,
and a client sees only what it uploaded. The routes answer 404 unless INTEGRATION_API_ENABLED=1, so a deployment exposes
them only on purpose. Not here yet: webhooks (the client polls).

Idempotency: POST /awbs may carry an Idempotency-Key header (1-255 printable ASCII characters), scoped to the caller's
owner. A first use creates the AWB (202). The same key with the same file and type_hint returns that AWB again (200) and
queues nothing new; with anything else it is 409. No key: every POST is a new AWB, as before. Keys live in Postgres
(idempotency_keys, unique per owner) and are written in the same transaction as the AWB, so a crash, a restart or two
racing requests cannot make two AWBs for one key. A crash after that commit but before the job is queued leaves the AWB
"queued" with no job; a retry with the key queues it, and so does the sweep at API start (batch.requeue_stranded).
"""

from __future__ import annotations

import hashlib
import string
from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from psycopg.errors import UniqueViolation
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import config
from app.db import SessionLocal
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.extraction_result import ExtractionResultRecord
from app.models.idempotency import IdempotencyKeyRecord
from app.modules.auth import Principal, caller
from app.modules.batch import (
    check_queue,
    enqueue_uploads,
    ensure_queued,
    read_uploads,
    register_uploads,
    require_template_selection,
)
from app.modules.export import build_export, field_status
from app.schemas.client_api import (
    AwbReviewSummary,
    AwbStatus,
    AwbStatusResponse,
    AwbSubmitResponse,
    ReviewState,
)

PREFIX = "/api/v1"
PENDING = ("queued", "processing", "retrying")
STATUS_HEADER = "X-AWB-Status"
IDEMPOTENCY_HEADER = "Idempotency-Key"
_KEY_CHARS = frozenset(string.printable) - frozenset(string.whitespace) | {" "}
_KEY_CONSTRAINT = "uq_idempotency_keys_owner_key"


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


def _review(session: Session, doc: BatchDocumentRecord) -> tuple[AwbReviewSummary, ReviewState]:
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
    skipped = sum((p.get("routing") or {}).get("state") == "skipped" for p in pages)
    summary = AwbReviewSummary(
        fields=len(statuses),
        settled=len(statuses) - unverified,
        awaiting_review=unverified,
        unrecognised_pages=len(pages) - skipped - len(stored),
    )
    return summary, _review_state(statuses, summary.unrecognised_pages)


def _review_state(statuses: list[str], unrecognised_pages: int) -> ReviewState:
    """
    From export.field_status of every field. A held field (spot_check or review tier) stays "unverified" until a person
    settles it, so any "unverified" means needs_review. An AWB with no fields at all also needs a person: there is
    nothing to deliver, and calling that auto_complete would claim a check that never happened.
    """
    if not statuses or unrecognised_pages or "unverified" in statuses:
        return "needs_review"
    if all(s == "auto" for s in statuses):
        return "auto_complete"
    return "reviewed"  # every field settled, at least one by a person ("confirmed" or "accepted")


def _status(doc: BatchDocumentRecord, state: ReviewState | None) -> AwbStatus:
    """The coarse status, derived from review_state so the two can never disagree."""
    if doc.status in PENDING:
        return "processing"
    if doc.status == "failed" or state is None:
        return "failed"
    return "awaiting_review" if state == "needs_review" else "completed"


def _assess(session: Session, doc: BatchDocumentRecord) -> tuple[AwbReviewSummary | None, ReviewState | None]:
    """The review summary and state of a document that has been read; (None, None) while processing or if it failed."""
    return _review(session, doc) if doc.status == "completed" else (None, None)


def _fingerprint(data: bytes, type_hint: str | None, read_all_pages: bool = False) -> str:
    """What makes two submissions "the same": the file's bytes, the type_hint and read_all_pages. Not the file name,
    which a client may regenerate on retry. The separator byte keeps a type_hint from running into the bytes. It is 0x00
    without read_all_pages, as before that option existed, so a key stored then still matches its retry; 0x01 with it."""
    separator = b"\x01" if read_all_pages else b"\x00"
    return hashlib.sha256((type_hint or "").encode() + separator + data).hexdigest()


def _valid_key(raw: str) -> str:
    key = raw.strip()
    if not 1 <= len(key) <= 255 or not set(key) <= _KEY_CHARS:
        raise HTTPException(
            status_code=422,
            detail={
                "reason_code": "invalid_idempotency_key",
                "message": f"{IDEMPOTENCY_HEADER} must be 1-255 printable ASCII characters",
            },
        )
    return key


def _find_key(session: Session, owner: str, key: str) -> IdempotencyKeyRecord | None:
    return session.scalars(
        select(IdempotencyKeyRecord).where(
            IdempotencyKeyRecord.owner == owner, IdempotencyKeyRecord.key == key
        )
    ).one_or_none()


def _replay(
    record: IdempotencyKeyRecord, fingerprint: str, principal: Principal, response: Response
) -> AwbSubmitResponse:
    """A key seen before: the AWB it made, if this is the same request (200), else 409. Queues the AWB if a crash left it
    registered but unqueued (ensure_queued does nothing otherwise), so a retry is also the repair."""
    if record.fingerprint != fingerprint:
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "idempotency_key_reused",
                "awb_id": record.batch_id,
                "message": f"this {IDEMPOTENCY_HEADER} was already used for a different file, type_hint or read_all_pages",
            },
        )
    with SessionLocal() as session:
        _, doc = _load(session, record.batch_id, principal)
        document_id = doc.id
    _queue_or_503(record.batch_id, document_id)
    with SessionLocal() as session:
        _, doc = _load(session, record.batch_id, principal)
        status = _status(doc, _assess(session, doc)[1])
    response.status_code = 200
    status_url, result_url = _urls(record.batch_id)
    return AwbSubmitResponse(awb_id=record.batch_id, status=status, status_url=status_url, result_url=result_url)


def _queue_or_503(awb_id: str, document_id: int) -> None:
    """Queues the AWB's job if it has none. With a key, a Redis failure here does not fail the AWB: it stays "queued"
    and the client's retry with the same key (or the start-up sweep) queues it."""
    try:
        ensure_queued(document_id)
    except RedisError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "reason_code": "queue_unavailable",
                "awb_id": awb_id,
                "message": f"the AWB is registered but could not be queued ({type(exc).__name__}); "
                f"retry with the same {IDEMPOTENCY_HEADER}",
            },
        )


def _is_key_conflict(exc: IntegrityError) -> bool:
    orig = exc.orig
    return isinstance(orig, UniqueViolation) and orig.diag.constraint_name == _KEY_CONSTRAINT


@router.post("/awbs", response_model=AwbSubmitResponse, status_code=202,
             dependencies=[Depends(require_template_selection)])
def submit_awb(
    response: Response,
    file: UploadFile = File(...),
    type_hint: str | None = Form(None),
    read_all_pages: bool = Form(False),
    idempotency_key: str | None = Header(None, alias=IDEMPOTENCY_HEADER),
    principal: Principal = Depends(caller),
) -> AwbSubmitResponse:
    """
    Accepts one AWB (PDF or image) and queues it; nothing is read before this returns.
    type_hint is optional and narrows template matching, as on the batch route. read_all_pages (optional) reads every
    page even when PAGE_ROUTING=skip_attachments would set attachment pages aside, as on the batch route.
    422 if oversized, 503 if the queue is down.
    With an Idempotency-Key (module docstring): 202 the first time, 200 with the same AWB on a repeat, 409 on a mismatch.
    """
    uploads = read_uploads([file])
    route = f"{PREFIX}/awbs"
    if idempotency_key is None:
        awb_id = enqueue_uploads(
            uploads, type_hint=type_hint, principal=principal, route=route, read_all_pages=read_all_pages
        )
    else:
        key = _valid_key(idempotency_key)
        fingerprint = _fingerprint(uploads[0][1], type_hint, read_all_pages)
        with SessionLocal() as session:
            seen = _find_key(session, principal.owner, key)
        if seen is not None:
            return _replay(seen, fingerprint, principal, response)

        check_queue()
        try:
            with SessionLocal() as session:
                awb_id, (document_id,) = register_uploads(
                    session, uploads, type_hint, principal, route, read_all_pages=read_all_pages
                )
                session.add(
                    IdempotencyKeyRecord(
                        owner=principal.owner, key=key, fingerprint=fingerprint, batch_id=awb_id,
                        created_at=datetime.now(timezone.utc),
                    )
                )
                session.commit()  # the AWB and its key, together or not at all
        except IntegrityError as exc:
            # Another request with this key committed first (Postgres made this one wait for it): answer as its replay.
            if not _is_key_conflict(exc):
                raise
            with SessionLocal() as session:
                winner = _find_key(session, principal.owner, key)
            if winner is None:  # only if the winner's batch was deleted in between
                raise
            return _replay(winner, fingerprint, principal, response)
        _queue_or_503(awb_id, document_id)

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
        review, state = _assess(session, doc)
        status = _status(doc, state)
        partial = doc.result or {}
        return AwbStatusResponse(
            awb_id=awb_id,
            filename=doc.filename,
            status=status,
            review_state=state,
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
    final: bool = Query(False),
    principal: Principal = Depends(caller),
) -> dict:
    """
    The structured JSON, in exactly the schema of the batch export, for an AWB that is awaiting_review or completed;
    the X-AWB-Status header says which. While awaiting review, strict mode emits unsettled values as null with the
    read beside them as `suggested`. 409 while processing, 422 if reading failed (the status carries the error).
    final=true: only a result nothing is held on (review_state reviewed or auto_complete), else 409 review_pending, so a
    client that must act only on settled values cannot take a partial result by mistake. The JSON is the same either way.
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
        _, state = _review(session, doc)
        if final and state == "needs_review":
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "review_pending",
                    "status": "awaiting_review",
                    "review_state": state,
                    "message": f"some values are still held for a person to check; poll {_urls(awb_id)[0]}",
                },
            )
        response.headers[STATUS_HEADER] = _status(doc, state)
        return build_export(session, awb_id, [doc], strict, principal)
