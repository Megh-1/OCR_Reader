"""
Batch processing (Phase 4): POST /documents/batch enqueues each uploaded document
as an RQ job on Redis and returns at once; GET /documents/batch/{id}/status reports
where every document stands and hands back the results of the finished ones.

The synchronous POST /documents/process is untouched. A batch job runs the same
pipeline (pipeline.prepare_document + pipeline.process_page) the endpoint does, so
a document gives the same answer either way.

Durable state lives in Postgres (batches / batch_documents), not in Redis: RQ keeps
job state only briefly, and a batch's status has to outlive that.

Failure handling, because the two kinds are not alike:
  * A file that cannot be ingested (wrong type, too big, corrupt) fails for good on
    the first attempt. The same bytes will fail the same way, so it is not retried.
  * Anything else that raises (a database or Tesseract hiccup, a timeout) is retried
    by RQ up to BATCH_MAX_RETRIES times with BATCH_RETRY_INTERVALS between attempts.
  * A retry must not redo pages that already finished: each finished page has
    written an extraction result and review-queue entries, and running it again
    would duplicate them. Progress is saved after every page and a retry resumes at
    the first unfinished one.
"""

from __future__ import annotations

import logging
import uuid
from time import perf_counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from redis import Redis
from redis.exceptions import RedisError
from rq import Retry, get_current_job
from rq.exceptions import NoSuchJobError
from rq.job import Job, JobStatus
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import (
    BATCH_JOB_TIMEOUT,
    BATCH_MAX_DOCUMENTS,
    BATCH_MAX_RETRIES,
    BATCH_RETRY_INTERVALS,
    MAX_UPLOAD_BYTES,
    PAGE_ROUTING,
)
from app.db import SessionLocal
from app.modules import audit, page_pipeline, page_routing, read_trace
from app.modules.auth import Principal, caller
from app.job_queue import get_queue
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.template import TemplateRecord
from app.modules.ingestion import IngestionError
from app.modules.template_store import get_latest_template
from app.schemas.document_types import DEFAULT_BASE_SCHEMA
from app.schemas.page_routing import PageRoute
from app.modules.pipeline import PageResult, ProcessDocumentResponse, prepare_document, process_page
from app.schemas.batch import (
    BatchDocumentStatus,
    BatchDocumentSubmitted,
    BatchStatusResponse,
    BatchSubmitResponse,
    BatchSummary,
    BatchTemplateSummary,
)

router = APIRouter()
log = logging.getLogger(__name__)

PENDING = ("queued", "processing", "retrying")
TERMINAL = ("completed", "failed")
ALL_STATUSES = PENDING + TERMINAL


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _batch_status(counts: dict[str, int]) -> str:
    """queued (nothing started) / processing (something still pending) / then how it ended."""
    total = sum(counts.values())
    if counts["queued"] == total:
        return "queued"
    if any(counts[s] for s in PENDING):
        return "processing"
    if counts["failed"] == total:
        return "failed"
    return "completed_with_errors" if counts["failed"] else "completed"


# --------------------------------------------------------------------------- submit


async def require_template_selection(request: Request) -> None:
    """Scope comes from a saved template. Never silently ignore an ad hoc field list."""
    form = await request.form()
    if any(key in form for key in ("fields", "field_ids", "selected_fields")):
        raise HTTPException(status_code=422, detail={
            "reason_code": "unsupported_field_list",
            "message": "Choose the saved template containing the requested fields with type_hint.",
        })


@router.post("/documents/batch", response_model=BatchSubmitResponse, status_code=202,
             dependencies=[Depends(require_template_selection)])
def submit_batch(
    files: list[UploadFile] = File(...), type_hint: Optional[str] = Form(None), principal: Principal = Depends(caller),
    read_all_pages: bool = Form(False),
) -> BatchSubmitResponse:
    """
    Accepts several documents, records them, enqueues one job each and returns a
    batch_id without processing anything. Nothing is enqueued unless the whole
    request is acceptable: too many files, or one over the size limit, rejects it all.
    (Every OTHER problem with a file - wrong type, corrupt - is that file's own failure,
    reported per document once a worker reaches it.)

    A sync def, so FastAPI runs it in a worker thread: reading up to
    BATCH_MAX_DOCUMENTS uploads and writing them to Postgres must not stall the event loop.
    """
    if len(files) > BATCH_MAX_DOCUMENTS:
        raise HTTPException(
            status_code=422,
            detail={"reason_code": "too_many_documents",
                    "message": f"{len(files)} documents submitted; a batch holds at most {BATCH_MAX_DOCUMENTS}"},
        )
    uploads = read_uploads(files)
    batch_id = enqueue_uploads(uploads, type_hint, principal, route="/documents/batch", read_all_pages=read_all_pages)
    return BatchSubmitResponse(
        batch_id=batch_id,
        status="queued",
        document_count=len(uploads),
        documents=[BatchDocumentSubmitted(index=i, filename=name, status="queued") for i, (name, _) in enumerate(uploads)],
        status_url=f"/documents/batch/{batch_id}/status",
    )


def read_uploads(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    """(filename, bytes) per upload; one file over MAX_UPLOAD_BYTES rejects the whole request (422)."""
    uploads = []
    for upload in files:
        data = upload.file.read()
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=422,
                detail={"reason_code": "oversized",
                        "message": f"{upload.filename!r} exceeds the max size of {MAX_UPLOAD_BYTES} bytes"},
            )
        uploads.append((upload.filename or "unnamed", data))
    return uploads


def check_queue() -> None:
    """503 if the job queue is unreachable. Called before writing anything: a document that could never run must not
    leave a row saying "queued"."""
    try:
        get_queue().connection.ping()
    except RedisError as exc:
        raise HTTPException(
            status_code=503,
            detail={"reason_code": "queue_unavailable", "message": f"the job queue is unreachable ({type(exc).__name__})"},
        )


def register_uploads(
    session: Session, uploads: list[tuple[str, bytes]], type_hint: Optional[str], principal: Principal, route: str,
    *, read_all_pages: bool = False,
) -> tuple[str, list[int]]:
    """
    Adds a batch of these uploads owned by the caller, its documents ("queued") and the upload audit event to the
    session, and returns (batch_id, document ids). Flushes but does not commit: the caller commits, together with
    anything that must exist only if the batch does (an idempotency key). Queue the documents after the commit.
    """
    batch_id = uuid.uuid4().hex
    now = _now()
    # A newly saved version can add fields while uploads wait in Redis.
    version = session.scalar(
        select(TemplateRecord.version).where(TemplateRecord.doc_type == type_hint).order_by(TemplateRecord.version.desc()).limit(1)
    ) if type_hint else None
    session.add(BatchRecord(id=batch_id, created_at=now, type_hint=type_hint, template_version=version, owner=principal.owner))
    # The models declare no relationship(), so SQLAlchemy does not know the documents depend on
    # the batch row and may insert them first (it did, and hit the foreign key).
    session.flush()
    records = [
        BatchDocumentRecord(batch_id=batch_id, position=i, filename=name, status="queued", attempts=0,
                            payload=data, created_at=now)
        for i, (name, data) in enumerate(uploads)
    ]
    if read_all_pages:
        # Assigned only when set: passing result=None to a JSONB column stores the JSON value null, not SQL NULL,
        # which readers that filter on "result IS NOT NULL" then take for a result.
        for record in records:
            record.result = {"read_all_pages": True}
    session.add_all(records)
    # No file names: they often carry the AWB number, and the audit trail outlives the documents.
    audit.record(session, "document.upload", principal.owner, batch_id=batch_id, route=route,
                 files=[audit.file_facts(data) for _, data in uploads])
    session.flush()
    return batch_id, [r.id for r in records]


def _job_id(document_id: int) -> str:
    return f"batchdoc-{document_id}"


def ensure_queued(document_id: int) -> bool:
    """
    Puts the document's job on the queue unless it needs none: True if this call queued it. Safe to call any number of
    times from any process, which is what lets a crash between committing a document and queueing it be repaired by a
    retry or a sweep without ever queueing it twice. Only a document still "queued" with no job in Redis is queued
    (a worker marks it "processing" as soon as it starts, and a waiting retry is still a job), and the decision is made
    holding the document's row lock, so two callers cannot both see "no job" and both queue it. Raises RedisError.
    """
    queue = get_queue()
    with SessionLocal() as session:
        record = session.scalars(
            select(BatchDocumentRecord).where(BatchDocumentRecord.id == document_id).with_for_update()
        ).one_or_none()
        if record is None or record.status != "queued" or Job.exists(_job_id(document_id), connection=queue.connection):
            return False
        queue.enqueue(
            process_batch_document, document_id,
            job_id=_job_id(document_id), retry=Retry(max=BATCH_MAX_RETRIES, interval=list(BATCH_RETRY_INTERVALS)),
            job_timeout=BATCH_JOB_TIMEOUT, result_ttl=3600, failure_ttl=86400,
        )
        return True  # leaving the block rolls back the (read-only) transaction and releases the lock


def requeue_stranded() -> int:
    """
    Queues every document left "queued" with no job, e.g. by an API process that died between committing it and
    queueing it. Run at API start (app/main.py). Returns how many it queued. Raises RedisError.
    """
    with SessionLocal() as session:
        ids = session.scalars(select(BatchDocumentRecord.id).where(BatchDocumentRecord.status == "queued")).all()
    requeued = sum(ensure_queued(document_id) for document_id in ids)
    if requeued:
        log.warning("queued %d document(s) that had been registered but never queued", requeued)
    return requeued


# RQ states in which a job will never run again. A document whose job reached one of these while the row is still
# pending lost its outcome: the job function records "retrying"/"failed" itself, so it did not get to run that code.
_ENDED_JOB_STATES = (JobStatus.FAILED, JobStatus.STOPPED, JobStatus.CANCELED)


def _max_job_lifetime() -> timedelta:
    """The longest a document's job can run from its first start: every attempt hitting the timeout, plus every retry wait.
    RQ kills a work-horse at BATCH_JOB_TIMEOUT, so past this no attempt can still be running, whatever Redis says."""
    waits = list(BATCH_RETRY_INTERVALS)[:BATCH_MAX_RETRIES]
    waits += [waits[-1] if waits else 0] * (BATCH_MAX_RETRIES - len(waits))  # RQ repeats the last interval
    return timedelta(seconds=BATCH_JOB_TIMEOUT * (BATCH_MAX_RETRIES + 1) + sum(waits) + 60)


def recover_lost(batch_id: str | None = None) -> int:
    """
    Settles pending documents whose job can no longer report. Returns how many it changed. Raises RedisError.

    A worker that dies mid-job (OOM kill, docker kill, host crash) never reaches the job's own error handling, so the row
    stays "processing". RQ then retries the job or, on the last attempt, marks it failed; in that case nothing would ever
    move the row again and the batch would never finish. This sweep closes that gap:
      * "queued" whose job ended or is gone (a restore or reset left a stale job, or none): queued afresh;
      * "processing"/"retrying" whose job ended (failed, stopped, cancelled): failed, with a worker_lost error;
      * "retrying" with no job, or "processing" with no job and first started longer ago than any attempt can run (Redis
        lost the job): queued again while attempts remain, else failed. A younger "processing" row may still have a live
        work-horse even though Redis forgot the job, so it is left alone rather than risk a second run of the same pages;
      * a job that is waiting, scheduled or running: left alone.
    Reads every job in one round trip without locks, then re-checks only the candidates under the row lock (as
    ensure_queued does). Run at API start and on each status read of a batch that still has pending documents.
    """
    with SessionLocal() as session:
        query = select(BatchDocumentRecord.id).where(BatchDocumentRecord.status.in_(PENDING))
        if batch_id is not None:
            query = query.where(BatchDocumentRecord.batch_id == batch_id)
        ids = list(session.scalars(query).all())
    if not ids:
        return 0
    connection = get_queue().connection
    jobs = Job.fetch_many([_job_id(i) for i in ids], connection=connection)
    # Only a job that is missing or ended can need anything; the common case (all live) stops here.
    candidates = [i for i, job in zip(ids, jobs) if job is None or job.get_status(refresh=False) in _ENDED_JOB_STATES]
    changed = sum(_recover_one(document_id, connection) for document_id in candidates)
    if changed:
        log.warning("settled %d batch document(s) whose job had stopped without recording an outcome", changed)
    return changed


def _recover_one(document_id: int, connection: Redis) -> bool:
    requeue = False
    with SessionLocal() as session:
        record = session.scalars(
            select(BatchDocumentRecord).where(BatchDocumentRecord.id == document_id).with_for_update()
        ).one_or_none()
        if record is None or record.status not in PENDING:
            return False
        try:
            job: Job | None = Job.fetch(_job_id(document_id), connection=connection)
            state = job.get_status(refresh=False)
        except NoSuchJobError:
            job, state = None, None
        if job is not None and state not in _ENDED_JOB_STATES:
            return False  # it came back to life between the first look and the lock: its own code records the outcome

        if record.status == "queued":
            requeue = True  # never started under this job: run it, whatever a stale job says
        elif job is not None:
            error = f"worker_lost: the job ended {state.value} without recording an outcome (attempt {record.attempts})"
        elif record.status == "processing" and (record.started_at is None or _now() - record.started_at < _max_job_lifetime()):
            return False  # Redis forgot the job, but a work-horse may still be on it
        elif record.attempts <= BATCH_MAX_RETRIES:
            requeue = True  # attempts left (RQ allows 1 + BATCH_MAX_RETRIES); finished pages are kept, so it resumes
        else:
            error = f"worker_lost: the job is gone and all {record.attempts} attempts were used"

        if requeue:
            if job is not None:
                job.delete()  # a stale ended job would make ensure_queued think it is already queued
            record.status = "queued"
        else:
            record.status, record.error = "failed", error
            record.finished_at, record.payload = _now(), None
        session.commit()
    if requeue:
        ensure_queued(document_id)  # takes the row lock again; safe against a concurrent caller
    return True


def enqueue_uploads(uploads: list[tuple[str, bytes]], type_hint: Optional[str], principal: Principal, route: str,
                    *, read_all_pages: bool = False) -> str:
    """
    Records a batch of these uploads owned by the caller, enqueues one job per document and returns the batch_id.
    Shared by POST /documents/batch and POST /api/v1/awbs without an Idempotency-Key, so both run the same worker,
    retries and audit. 503 if the queue is unreachable before anything is written, or fails part-way (the unqueued
    documents are marked failed).
    """
    check_queue()
    with SessionLocal() as session:
        batch_id, document_ids = register_uploads(session, uploads, type_hint, principal, route, read_all_pages=read_all_pages)
        session.commit()

    enqueued = 0
    try:
        for document_id in document_ids:
            ensure_queued(document_id)
            enqueued += 1
    except RedisError as exc:
        # Redis went away mid-way. Documents already enqueued will still run; the rest never will,
        # so say so on their rows rather than leave them "queued" forever.
        _fail_unqueued(document_ids[enqueued:], f"could not be queued: {type(exc).__name__}")
        raise HTTPException(
            status_code=503,
            detail={"reason_code": "queue_unavailable", "batch_id": batch_id,
                    "message": f"the queue failed after {enqueued} of {len(document_ids)} documents were queued; "
                               f"see the batch status for which"},
        )
    return batch_id


def _fail_unqueued(document_ids: list[int], error: str) -> None:
    with SessionLocal() as session:
        for document_id in document_ids:
            record = session.get(BatchDocumentRecord, document_id)
            record.status, record.error, record.payload, record.finished_at = "failed", error, None, _now()
        session.commit()


# --------------------------------------------------------------------------- status


@router.get("/documents/batch", response_model=list[BatchSummary])
def list_batches(limit: int = Query(20, ge=1, le=100), principal: Principal = Depends(caller)) -> list[BatchSummary]:
    """Recent batches, newest first, with per-status document counts (no results, no payloads)."""
    with SessionLocal() as session:
        query = select(BatchRecord).order_by(BatchRecord.created_at.desc()).limit(limit)
        if principal.only_own is not None:
            query = query.where(BatchRecord.owner == principal.only_own)
        batches = session.scalars(query).all()
        ids = [b.id for b in batches]
        rows = session.execute(
            select(BatchDocumentRecord.batch_id, BatchDocumentRecord.status).where(BatchDocumentRecord.batch_id.in_(ids))
        ).all() if ids else []
    counts = {b.id: {status: 0 for status in ALL_STATUSES} for b in batches}
    for batch_id, status in rows:
        counts[batch_id][status] += 1
    return [
        BatchSummary(batch_id=b.id, created_at=b.created_at, type_hint=b.type_hint, status=_batch_status(counts[b.id]),
                     document_count=sum(counts[b.id].values()), counts=counts[b.id])
        for b in batches
    ]


@router.get("/documents/batch/{batch_id}/status", response_model=BatchStatusResponse)
def batch_status(batch_id: str, principal: Principal = Depends(caller)) -> BatchStatusResponse:
    with SessionLocal() as session:
        batch = session.get(BatchRecord, batch_id)
        if batch is None or not principal.may_see(batch.owner):
            raise HTTPException(status_code=404, detail=f"No batch found for id {batch_id}")
        pending = session.scalar(
            select(func.count()).where(BatchDocumentRecord.batch_id == batch_id, BatchDocumentRecord.status.in_(PENDING))
        )
    if pending:
        # Settle documents whose worker died, so a poll sees the batch finish. Done with no session held (recover_lost opens
        # its own), and a status read must not fail because Redis is down: the rows are then reported as they stand.
        try:
            recover_lost(batch_id)
        except RedisError as exc:
            log.warning("could not check batch %s for lost jobs: %s", batch_id, exc)
    with SessionLocal() as session:
        batch = session.get(BatchRecord, batch_id)
        if batch is None:  # deleted between the two reads
            raise HTTPException(status_code=404, detail=f"No batch found for id {batch_id}")
        records = session.scalars(
            select(BatchDocumentRecord).where(BatchDocumentRecord.batch_id == batch_id).order_by(BatchDocumentRecord.position)
        ).all()

        counts = {status: 0 for status in ALL_STATUSES}
        documents = []
        summary = BatchTemplateSummary(by_template={}, unmatched={})
        for record in records:
            counts[record.status] += 1
            partial = record.result or {}
            for page in partial.get("pages", []):
                summary.pages += 1
                for engine in page.get("engines_down") or []:
                    summary.engines_down[engine] = summary.engines_down.get(engine, 0) + 1
                route = page.get("routing") or {}
                if route.get("state") == "skipped":
                    summary.attachments_skipped += 1
                elif page.get("confirmed"):
                    name = (page.get("result") or {}).get("template_id", "?")
                    summary.by_template[name] = summary.by_template.get(name, 0) + 1
                else:
                    reason = page.get("reason") or "unknown"
                    summary.unmatched[reason] = summary.unmatched.get(reason, 0) + 1
            documents.append(
                BatchDocumentStatus(
                    index=record.position,
                    filename=record.filename,
                    status=record.status,
                    attempts=record.attempts,
                    error=record.error,
                    pages_done=len(partial.get("pages", [])),
                    page_count=partial.get("page_count"),
                    result=record.result if record.status == "completed" else None,
                    started_at=record.started_at,
                    finished_at=record.finished_at,
                )
            )
        return BatchStatusResponse(
            batch_id=batch.id,
            status=_batch_status(counts),
            created_at=batch.created_at,
            type_hint=batch.type_hint,
            counts=counts,
            documents=documents,
            summary=summary,
        )


# --------------------------------------------------------------------------- the job


def process_batch_document(document_id: int) -> None:
    """
    The RQ job: runs one batch document through the pipeline. Must be importable by
    name from a worker process, so it lives at module level.
    """
    with SessionLocal() as session:
        record = session.get(BatchDocumentRecord, document_id)
        if record is None:
            log.warning("batch document %s no longer exists; dropping its job", document_id)
            return
        if record.status in TERMINAL:
            return  # a redelivered job must not redo finished work
        record.status = "processing"
        record.attempts += 1
        record.started_at = record.started_at or _now()
        payload, filename = record.payload, record.filename
        batch = session.get(BatchRecord, record.batch_id)
        type_hint, version, owner = batch.type_hint, batch.template_version, batch.owner
        attempt = record.attempts
        trace_document = (record.batch_id, record.position, attempt)
        session.commit()

    log.info("batch document %s: attempt %d", document_id, attempt)
    try:
        with read_trace.document(*trace_document):
            _run(document_id, payload, filename, type_hint, owner, version)
    except IngestionError as exc:
        # Permanent: return normally so RQ does not retry it.
        _finish(document_id, "failed", error=f"{exc.reason_code}: {exc}")
        log.info("batch document %s failed ingestion (%s); not retrying", document_id, exc.reason_code)
        return
    except Exception as exc:
        job = get_current_job()
        # RQ decides whether to retry from the same field; ask it, rather than counting attempts ourselves.
        will_retry = job is not None and job.should_retry
        _record_error(document_id, "retrying" if will_retry else "failed", f"{type(exc).__name__}: {exc}")
        log.exception("batch document %s attempt %d failed (%s)", document_id, attempt,
                      "will retry" if will_retry else "giving up")
        raise


class InferenceUnavailable(RuntimeError):
    """No configured page engine answers: retry the whole document later rather than write a read made without them."""


def _check_inference() -> None:
    """
    Before any page is read: if page mode is on and none of its engines answers, and RQ will retry this job, raise so it does.
    On the last attempt (or outside a worker) the document is read without them: the template path's values are capped at
    spot_check (pipeline.py) and an unmatched page goes to a person, so the AWB is needs_review and nothing is auto.
    """
    if not page_pipeline.enabled():
        return
    specs = page_pipeline.configured_specs()
    if not specs or page_pipeline.engines_reachable(specs):
        return
    job = get_current_job()
    if job is not None and job.should_retry:
        raise InferenceUnavailable(f"inference_unavailable: no page engine answers ({', '.join(sorted({s.url for s in specs}))})")
    log.warning("no page engine answers and no retry is left: reading without them; nothing on this document can be auto")


def _run(document_id: int, payload: bytes, filename: str, type_hint: Optional[str], owner: Optional[str] = None,
         template_version: Optional[int] = None) -> None:
    start = perf_counter()
    pages, metadata, text_layers = prepare_document(payload, filename, type_hint)
    render_s = perf_counter() - start
    _check_inference()  # after ingestion (a bad file fails for good), before any page writes a result

    with SessionLocal() as session:
        partial = session.get(BatchDocumentRecord, document_id).result or {}
    done = list(partial.get("pages", []))
    timing = dict(partial.get("batch_timing") or {})
    timing["ingestion_s"] = round(timing.get("ingestion_s", 0) + render_s, 3)
    routes = partial.get("page_routes")
    read_all_pages = partial.get("read_all_pages", False)
    if routes is None and not done and len(pages) > 1 and PAGE_ROUTING != "off":
        template = get_latest_template(type_hint) if type_hint else None
        if not type_hint or (template is not None and template.hints.base_schema == DEFAULT_BASE_SCHEMA):
            plans, routing_s = page_routing.plan(pages, text_layers, allow_skips=PAGE_ROUTING == "skip_attachments" and not read_all_pages)
            routes = [p.model_dump(mode="json") for p in plans]
            timing["routing_s"] = routing_s
            _save(document_id, {"filename": metadata.filename, "page_count": metadata.page_count,
                                "pages": done, "page_routes": routes, "batch_timing": timing, "read_all_pages": read_all_pages})

    # Reuse the saved route plan on retry, even if configuration changed. Every
    # original page consumes one position, including pages set aside by routing.
    for i in range(len(done), len(pages)):
        route = PageRoute.model_validate(routes[i]) if routes else None
        with read_trace.page(i):
            if route is not None and route.state == "skipped":
                # Routing set this page aside: the trace records it as skipped, so its targets count as missing, not absent.
                read_trace.path("skipped")
                result = PageResult(page_index=i, confirmed=False, reader="none", routing=route)
            else:
                start = perf_counter()
                result = process_page(pages[i], i, type_hint, text_layers[i], owner=owner, template_version=template_version)
                timing["extraction_s"] = round(timing.get("extraction_s", 0) + perf_counter() - start, 3)
                if route is not None:
                    result.routing = route.model_copy(update={"state": "extracted"})
            read_trace.final(result)
        done.append(result.model_dump(mode="json"))
        _save(document_id, {"filename": metadata.filename, "page_count": metadata.page_count,
                            "pages": done, "page_routes": routes, "batch_timing": timing, "read_all_pages": read_all_pages})

    # Do not publish a complete result until every original page has an outcome.
    body = ProcessDocumentResponse(filename=metadata.filename, page_count=metadata.page_count, pages=done, batch_timing=timing)
    _finish(document_id, "completed", result=body.model_dump(mode="json"))


def _save(document_id: int, result: dict) -> None:
    with SessionLocal() as session:
        session.get(BatchDocumentRecord, document_id).result = result
        session.commit()


def _finish(document_id: int, status: str, error: Optional[str] = None, result: Optional[dict] = None) -> None:
    with SessionLocal() as session:
        record = session.get(BatchDocumentRecord, document_id)
        record.status = status
        record.finished_at = _now()
        record.payload = None  # terminal: the upload is no longer needed
        if result is not None:
            record.result = result
            record.error = None
        if error is not None:
            record.error = error
        session.commit()


def _record_error(document_id: int, status: str, error: str) -> None:
    """Note a failed attempt. A document that is going to be retried keeps its payload; one that is not does not."""
    with SessionLocal() as session:
        record = session.get(BatchDocumentRecord, document_id)
        record.status, record.error = status, error
        if status == "failed":
            record.finished_at, record.payload = _now(), None
        session.commit()
