"""
Module 8 - Output Compiler.

Assembles Module 7's ValidationSummary into the final artifact and persists
it. Deliberately stops there: no review-queue enqueueing happens here.
Module 9 doesn't exist yet, and stubbing a fake queue table or a
placeholder call to a module that isn't built would be scope creep this
module doesn't need. A flagged field means the record's overall_status
becomes "needs_review" - it does NOT mean the accepted fields get dropped
or hidden; every field from Module 7's output (accepted or flagged) is
carried through, since Module 7 already guarantees an exhaustive,
non-overlapping partition and re-deriving or second-guessing that split
here is not this module's job.
"""

from __future__ import annotations

import hashlib
import io
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from PIL import Image
from pydantic import BaseModel
from sqlalchemy import and_, or_, select

from app.config import ORIGINAL_PAGE_JPEG_QUALITY, ORIGINAL_PAGE_MAX_LONG_EDGE_PX, REVIEW_IMAGE_JPEG_QUALITY, REVIEW_IMAGE_MAX_WIDTH
from app.db import SessionLocal
from app.modules import audit
from app.modules.auth import Principal, caller
from app.models.extraction_result import ExtractionResultRecord, PageOriginalRecord
from app.models.review_queue import ReviewQueueRecord
from app.modules.trust import clear_trust_cache
from app.modules.validation import ValidationSummary
from app.schemas.extraction_result import CompiledResult, FieldResult, FieldValueUpdate

router = APIRouter()


def compile_output(template_id: str, version: int, validation_summary: ValidationSummary) -> CompiledResult:
    fields: dict[str, FieldResult] = {}

    for field_id, result in validation_summary.accepted.items():
        fields[field_id] = FieldResult(
            field_id=result.field_id, value=result.value, confidence=result.confidence,
            needs_review=False, reasons=result.reasons, approval_tier=result.approval_tier,
        )
    for field_id, result in validation_summary.flagged.items():
        fields[field_id] = FieldResult(
            field_id=result.field_id, value=result.value, confidence=result.confidence,
            needs_review=True, reasons=result.reasons, approval_tier=result.approval_tier,
        )

    # A single flagged field is enough to mark the whole record for review -
    # note this rule alone also covers the zero-fields edge case: an empty
    # .flagged dict (whether or not anything was accepted either) means
    # "complete", since there is nothing to review by definition.
    overall_status = "needs_review" if validation_summary.flagged else "complete"

    return CompiledResult(
        template_id=template_id,
        version=version,
        extracted_at=datetime.now(timezone.utc),
        overall_status=overall_status,
        fields=fields,
    )


def persist_result(
    compiled_result: CompiledResult, page_image: bytes | None = None, page_meta: dict | None = None, original_page: dict | None = None,
    page_words: dict | None = None, owner: str | None = None, engine_config: dict | None = None,
) -> int:
    """
    Inserts one log-entry row. Uses Pydantic's typed serialization
    (model_dump(mode="json")) rather than manually re-building the fields
    dict by hand - model_dump_json() specifically would hand SQLAlchemy's
    JSONB column a JSON-encoded *string*, which a JSONB bind parameter
    would store as a quoted string value rather than a real nested object;
    model_dump(mode="json") produces the equivalent JSON-safe Python dict
    that a JSONB column actually expects.

    `page_image` is optional: callers that have the page this ran against
    pass it so Module 9's reviewer can see the real document, but a result
    is perfectly valid without one.

    `page_meta` is the page's orientation / quality / VLM-input record. `original_page` is the page as ingested, kept for audit in its own table: the
    dict `make_original_record` returns. Neither takes part in any decision.
    """
    fields_json = compiled_result.model_dump(mode="json")["fields"]

    with SessionLocal() as session:
        record = ExtractionResultRecord(
            template_id=compiled_result.template_id,
            template_version=compiled_result.version,
            template_matched=compiled_result.template_matched,
            extracted_at=compiled_result.extracted_at,
            overall_status=compiled_result.overall_status,
            fields=fields_json,
            page_image=page_image,
            page_meta=page_meta,
            page_words=page_words,
            owner=owner,
        )
        session.add(record)
        session.flush()
        if original_page is not None:
            session.add(PageOriginalRecord(extraction_result_id=record.id, **original_page))
        _audit_extraction(session, record, compiled_result, engine_config or {})
        session.commit()
        return record.id


def _audit_extraction(session, record: ExtractionResultRecord, compiled_result: CompiledResult, engine_config: dict) -> None:
    """What read the page and with which settings, and what was approved on what grounds. No field values."""
    auto, held = {}, {}
    for field_id, f in compiled_result.fields.items():
        if f.approval_tier == "auto":
            auto[field_id] = {"basis": f.auto_basis or "rules", "engines": f.engines, "grounded": f.grounded,
                              "field_associated": f.field_associated, "agreed": f.agreed,
                              "association_source": (f.association or {}).get("source") if f.field_associated else None}
        else:
            held[field_id] = {"tier": f.approval_tier, "reasons": f.reasons}
    audit.record(
        session, "extraction.completed", audit.SYSTEM, result_id=record.id, requested_by=record.owner, template_id=record.template_id,
        template_version=record.template_version, template_matched=record.template_matched, status=record.overall_status,
        engine_config=engine_config,
    )
    audit.record(session, "approval.decided", audit.SYSTEM, result_id=record.id, auto=auto, held=held)


def make_review_render(image_bytes: bytes, max_width: int = REVIEW_IMAGE_MAX_WIDTH) -> bytes:
    """
    Downscales a page to something sensible to store and serve for review.
    Full-resolution pages run to tens of megabytes; the review canvas is a
    few hundred pixels wide, and every stored bbox is a relative percentage,
    so a smaller render addresses exactly the same regions.
    """
    image = Image.open(io.BytesIO(image_bytes))
    if image.mode != "RGB":
        image = image.convert("RGB")
    if image.width > max_width:
        height = round(image.height * max_width / image.width)
        image = image.resize((max_width, height), Image.LANCZOS)

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=REVIEW_IMAGE_JPEG_QUALITY)
    return buffer.getvalue()


def make_original_record(image_bytes: bytes) -> dict:
    """
    The page as ingested, in the form PageOriginalRecord stores for audit. With ORIGINAL_PAGE_MAX_LONG_EDGE_PX = 0 the bytes are kept exactly (lossless);
    otherwise a page longer than the cap is downscaled to it, and the page is stored as a JPEG (a page that is already an image the size of a scan
    takes a few hundred KB this way, against several MB as a PNG). The sha256 is always that of the page as ingested.
    """
    with Image.open(io.BytesIO(image_bytes)) as source:
        source_size = source.size
        media_type = Image.MIME.get(source.format or "PNG", "image/png")
        if ORIGINAL_PAGE_MAX_LONG_EDGE_PX <= 0:
            stored, size = image_bytes, source_size
        else:
            image = source.convert("RGB")
            longest = max(image.size)
            if longest > ORIGINAL_PAGE_MAX_LONG_EDGE_PX:
                factor = ORIGINAL_PAGE_MAX_LONG_EDGE_PX / longest
                image = image.resize((round(image.width * factor), round(image.height * factor)), Image.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=ORIGINAL_PAGE_JPEG_QUALITY)
            stored, size, media_type = buffer.getvalue(), image.size, "image/jpeg"
    return {
        "image": stored, "media_type": media_type, "width": size[0], "height": size[1],
        "source_width": source_size[0], "source_height": source_size[1], "sha256": hashlib.sha256(image_bytes).hexdigest(),
    }


def _record_to_compiled_result(record: ExtractionResultRecord) -> CompiledResult:
    # Re-validates the JSONB payload back into typed FieldResult objects on
    # the way out - schema-checked on read, not just on write.
    return CompiledResult(
        template_id=record.template_id,
        version=record.template_version,
        template_matched=record.template_matched,
        extracted_at=record.extracted_at,
        overall_status=record.overall_status,
        fields=record.fields,
    )


class ResultSummary(BaseModel):
    id: int
    template_id: str
    version: int
    extracted_at: datetime
    overall_status: str
    field_count: int
    # fields per approval_tier; "unknown" counts results stored before tiers existed
    tier_counts: dict[str, int]
    has_image: bool
    quality_flags: list[str] = []  # advisory notes about the page image (page_quality.py); [] when none or not measured
    # Uploaded with a chosen template: {"requested": template id, "status": "matched" | "no_match" | ...}; None without one.
    template_hint: Optional[dict] = None
    set_aside: bool = False  # a chosen template the page did not match: read another way, shown apart in Results


def _require_result(result_id: int, principal: Principal) -> None:
    """404 for a result that does not exist or belongs to another client."""
    with SessionLocal() as session:
        row = session.execute(select(ExtractionResultRecord.id, ExtractionResultRecord.owner).where(ExtractionResultRecord.id == result_id)).first()
    if row is None or not principal.may_see(row.owner):
        raise HTTPException(status_code=404, detail=f"No result found for id {result_id}")


@router.get("/results", response_model=list[ResultSummary])
def list_results(
    limit: int = Query(50, ge=1, le=200), template_id: Optional[str] = None, set_aside: Optional[bool] = None,
    principal: Principal = Depends(caller),
) -> list[ResultSummary]:
    """Newest first. Selects columns explicitly so the stored page images are never loaded."""
    stmt = select(
        ExtractionResultRecord.id, ExtractionResultRecord.template_id, ExtractionResultRecord.template_version,
        ExtractionResultRecord.extracted_at, ExtractionResultRecord.overall_status, ExtractionResultRecord.fields,
        ExtractionResultRecord.page_image.isnot(None), ExtractionResultRecord.page_meta,
    ).order_by(ExtractionResultRecord.id.desc()).limit(limit)
    if template_id is not None:
        stmt = stmt.where(ExtractionResultRecord.template_id == template_id)
    if set_aside is not None:  # a chosen template the page did not match
        status = ExtractionResultRecord.page_meta["template_hint"]["status"].astext
        stmt = stmt.where(and_(status.isnot(None), status != "matched") if set_aside else or_(status.is_(None), status == "matched"))
    if principal.only_own is not None:
        stmt = stmt.where(ExtractionResultRecord.owner == principal.only_own)
    with SessionLocal() as session:
        rows = session.execute(stmt).all()
    summaries = []
    for rid, tid, version, extracted_at, status, fields, has_image, meta in rows:
        counts = {"auto": 0, "spot_check": 0, "review": 0, "unknown": 0}
        for field in fields.values():
            counts[field.get("approval_tier") or "unknown"] += 1
        summaries.append(ResultSummary(
            id=rid, template_id=tid, version=version, extracted_at=extracted_at, overall_status=status,
            field_count=len(fields), tier_counts=counts, has_image=bool(has_image),
            quality_flags=((meta or {}).get("quality") or {}).get("flags", []),
            template_hint=(meta or {}).get("template_hint"),
            set_aside=((meta or {}).get("template_hint") or {}).get("status") not in (None, "matched"),
        ))
    return summaries


@router.get("/results/{result_id}", response_model=CompiledResult)
def get_result(result_id: int, principal: Principal = Depends(caller)) -> CompiledResult:
    with SessionLocal() as session:
        record = session.get(ExtractionResultRecord, result_id)
    if record is None or not principal.may_see(record.owner):
        raise HTTPException(status_code=404, detail=f"No result found for id {result_id}")
    return _record_to_compiled_result(record)


@router.patch("/results/{result_id}/fields/{field_id}", response_model=FieldResult)
def correct_result_field(result_id: int, field_id: str, body: FieldValueUpdate, principal: Principal = Depends(caller)) -> FieldResult:
    """
    Direct correction from the Results screen: writes a field's value on an already-persisted
    result, independent of the review queue - the field need never have been flagged (an `auto`
    field can be corrected too, if a person later notices it's wrong), and if it WAS flagged,
    there need not still be a pending queue entry for it.

    Same write pattern as review_queue.resolve_field_review (reassign the whole `fields` dict so
    SQLAlchemy sees the JSONB column change, recompute overall_status from scratch), plus one
    thing that function doesn't need to do: if a field_review or spot_check entry is STILL
    pending for this exact (result, field), it is resolved here too - leaving it dangling would
    have the Review queue keep asking for a value that's already fixed.
    """
    with SessionLocal() as session:
        # Locks, in the same order as a review save (queue entry, then result), so neither overwrites the other's write.
        waiting = session.execute(
            select(ReviewQueueRecord).where(
                ReviewQueueRecord.status == "pending",
                ReviewQueueRecord.entry_type.in_(("field_review", "spot_check")),
                ReviewQueueRecord.payload["extraction_result_id"].astext == str(result_id),
                ReviewQueueRecord.payload["field_id"].astext == field_id,
            ).order_by(ReviewQueueRecord.id).with_for_update()
        ).scalars().all()
        record = session.get(ExtractionResultRecord, result_id, with_for_update=True)
        if record is None:
            raise HTTPException(status_code=404, detail=f"No result found for id {result_id}")
        if field_id not in record.fields:
            raise HTTPException(status_code=404, detail=f"Result {result_id} has no field {field_id!r}")

        updated_fields = dict(record.fields)
        updated_field = dict(updated_fields[field_id])
        machine_value = updated_field["value"]
        updated_field["value"] = body.value
        updated_field["needs_review"] = False
        updated_field["verified_by"] = "person"
        updated_fields[field_id] = updated_field
        record.fields = updated_fields
        from app.modules.engine_selection.store import record_label  # a person's correction is a label too
        record_label(session, record.template_id, record.template_version, record.id, field_id, body.value, machine_value, None)
        audit.record(
            session, "field.corrected" if body.value != machine_value else "field.confirmed", principal.owner, result_id=record.id,
            field_id=field_id, previous=machine_value, new=body.value, via="results_screen",
            template_id=record.template_id, schema_version=record.template_version,
        )

        if not any(f["needs_review"] for f in updated_fields.values()):
            record.overall_status = "complete"

        for row in waiting:
            row.status = "resolved"
            row.resolved_at = datetime.now(timezone.utc)
            row.resolution = {"entry_type": row.entry_type, "confirmed_value": body.value}

        # A value approved as `auto` because its field was trusted, and then corrected by a person, is exactly the
        # error the trust has to hear about. It has no queue entry to resolve, so one is written already resolved:
        # that is what trust.py counts.
        if (
            updated_field.get("auto_basis") == "trusted_field"
            and " ".join(body.value.split()) != " ".join(machine_value.split())
        ):
            session.add(ReviewQueueRecord(
                entry_type="spot_check", status="resolved", created_at=datetime.now(timezone.utc),
                resolved_at=datetime.now(timezone.utc),
                payload={"entry_type": "spot_check", "extraction_result_id": result_id, "field_id": field_id,
                         "original_value": machine_value, "confidence": updated_field.get("confidence") or 0.0,
                         "why": "below_auto_threshold", "audit": False},
                resolution={"entry_type": "spot_check", "confirmed_value": body.value, "via": "single"},
            ))
            updated_field["auto_basis"] = None  # a person has now set this value; it no longer rests on the trust
            clear_trust_cache()

        session.commit()  # one transaction: the result write and any queue resolution land together
        return FieldResult(**updated_field)


@router.get("/results/{result_id}/locate")
def locate_result_field(result_id: int, field_id: str = Query(..., min_length=1), principal: Principal = Depends(caller)) -> dict:
    """The evidence for one field on the stored page (app/modules/evidence.py): `status`, whether it is `reliable`, the `boxes` to mark and,
    when the place is uncertain, every `candidates` place. Boxes are fractions of the stored page image. Display only."""
    from app.modules.evidence import evidence_for

    _require_result(result_id, principal)
    with SessionLocal() as session:
        outcome = evidence_for(session, [(result_id, field_id)])[(result_id, field_id)]
    if outcome["status"] == "missing":
        raise HTTPException(status_code=404, detail=f"Result {result_id} has no field {field_id!r}")
    if outcome["status"] == "no_image":
        raise HTTPException(status_code=404, detail=f"Result {result_id} has no stored page image")
    return {"field_id": field_id, **outcome}


@router.get("/results/{result_id}/page")
def get_result_page(result_id: int, principal: Principal = Depends(caller)) -> dict:
    """What was measured about the page this result came from: orientation, quality measurements and advisory flags, and which image the page
    engines were shown. Display and audit only; none of it takes part in a field's tier."""
    _require_result(result_id, principal)
    with SessionLocal() as session:
        meta = session.scalar(select(ExtractionResultRecord.page_meta).where(ExtractionResultRecord.id == result_id))
        exists = session.scalar(select(ExtractionResultRecord.id).where(ExtractionResultRecord.id == result_id))
        has_original = session.scalar(select(PageOriginalRecord.extraction_result_id).where(PageOriginalRecord.extraction_result_id == result_id)) is not None
    if exists is None:
        raise HTTPException(status_code=404, detail=f"No result found for id {result_id}")
    return {"result_id": result_id, "has_original": has_original, **(meta or {})}


@router.get("/results/{result_id}/original")
def get_result_original(result_id: int, principal: Principal = Depends(caller)) -> Response:
    """The page as it was ingested, before any orientation fix or preprocessing (audit copy; see make_original_record)."""
    _require_result(result_id, principal)
    with SessionLocal() as session:
        row = session.get(PageOriginalRecord, result_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Result {result_id} has no stored original page")
    return Response(content=row.image, media_type=row.media_type, headers={"X-Page-Sha256": row.sha256})


@router.get("/results/{result_id}/image")
def get_result_image(result_id: int, principal: Principal = Depends(caller)) -> Response:
    """The page this extraction ran against, for Module 9's review view."""
    with SessionLocal() as session:
        record = session.get(ExtractionResultRecord, result_id)
    if record is None or not principal.may_see(record.owner):
        raise HTTPException(status_code=404, detail=f"No result found for id {result_id}")
    if record.page_image is None:
        raise HTTPException(status_code=404, detail=f"Result {result_id} has no stored page image")
    return Response(content=record.page_image, media_type="image/jpeg")
