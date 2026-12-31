"""
Retention: how long each kind of stored data is kept, applied only when somebody runs it (scripts/apply_retention.py).

Nothing here runs on its own and nothing has a default period. A category is deleted only when the policy file gives it a number of
days, and only with --apply when the policy also says who approved it and when. Without that, the run counts what would go.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, text

from app.db import SessionLocal
from app.models.audit import AuditEventRecord
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.engine_selection import LabelledExampleRecord
from app.models.extraction_result import ExtractionResultRecord, PageOriginalRecord
from app.models.review_queue import ReviewQueueRecord
from app.modules import audit
from app.modules.trust import clear_trust_cache

IN_FLIGHT = ("queued", "processing", "retrying")
BACKUP_SUFFIXES = (".sql", ".dump", ".gz", ".bak", ".zip", ".age", ".gpg")


class Days(BaseModel):
    """Days each category is kept, counted from when it was created. None: kept, never deleted by this."""

    model_config = ConfigDict(extra="forbid")

    uploads: Optional[int] = Field(default=None, ge=1)  # the uploaded file, if still stored
    page_originals: Optional[int] = Field(default=None, ge=1)  # each page as ingested
    page_images: Optional[int] = Field(default=None, ge=1)  # the page the Review screen shows
    ocr_evidence: Optional[int] = Field(default=None, ge=1)  # the page's words and each value's source text
    records: Optional[int] = Field(default=None, ge=1)  # extracted records, their review entries, labels and batches
    audit: Optional[int] = Field(default=None, ge=1)  # the audit trail, which holds corrected values
    backups: Optional[int] = Field(default=None, ge=1)  # database dumps in backups_dir


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved_by: str = ""
    approved_on: Optional[date] = None
    days: Days = Days()
    backups_dir: str = ""

    @property
    def approved(self) -> bool:
        return bool(self.approved_by.strip()) and self.approved_on is not None and self.approved_on <= date.today()


class NotApprovedError(Exception):
    pass


def load_policy(path: Path) -> Policy:
    return Policy.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


# Each category: how many rows are due at `cutoff`, and, with `apply`, remove them. The caller commits.


def _uploads(session, cutoff: datetime, apply: bool) -> int:
    rows = session.scalars(select(BatchDocumentRecord).where(
        BatchDocumentRecord.payload.is_not(None), BatchDocumentRecord.created_at < cutoff, BatchDocumentRecord.status.not_in(IN_FLIGHT),
    )).all()
    if apply:
        for row in rows:
            row.payload = None
    return len(rows)


def _old_results(cutoff: datetime):
    return select(ExtractionResultRecord.id).where(ExtractionResultRecord.extracted_at < cutoff)


def _page_originals(session, cutoff: datetime, apply: bool) -> int:
    ids = session.scalars(select(PageOriginalRecord.extraction_result_id).where(PageOriginalRecord.extraction_result_id.in_(_old_results(cutoff)))).all()
    if apply and ids:
        session.execute(delete(PageOriginalRecord).where(PageOriginalRecord.extraction_result_id.in_(ids)))
    return len(ids)


def _page_images(session, cutoff: datetime, apply: bool) -> int:
    rows = session.scalars(select(ExtractionResultRecord).where(
        ExtractionResultRecord.extracted_at < cutoff, ExtractionResultRecord.page_image.is_not(None),
    )).all()
    if apply:
        for row in rows:
            row.page_image = None
    return len(rows)


def _ocr_evidence(session, cutoff: datetime, apply: bool) -> int:
    due = 0
    query = select(ExtractionResultRecord).where(ExtractionResultRecord.extracted_at < cutoff)
    if apply:
        # `fields` is rewritten whole, so lock each row and read it again (review_queue.lock_results), or a correction saved
        # during the run is overwritten. The flush keeps what earlier categories changed on rows read before the lock.
        session.flush()
        query = query.order_by(ExtractionResultRecord.id).with_for_update().execution_options(populate_existing=True)
    for row in session.scalars(query):
        has_source = any(f.get("source_text") for f in row.fields.values())
        if row.page_words is None and not has_source:
            continue
        due += 1
        if apply:
            row.page_words = None
            row.fields = {fid: {**f, "source_text": None} for fid, f in row.fields.items()}
    return due


def _records(session, cutoff: datetime, apply: bool) -> int:
    ids = set(session.scalars(_old_results(cutoff)))
    busy = set(session.scalars(select(BatchDocumentRecord.batch_id).where(BatchDocumentRecord.status.in_(IN_FLIGHT))))
    batches = [b for b in session.scalars(select(BatchRecord.id).where(BatchRecord.created_at < cutoff)) if b not in busy]
    if not apply:
        return len(ids) + len(batches)
    entries = [
        r.id for r in session.scalars(select(ReviewQueueRecord))
        if r.payload.get("extraction_result_id") in ids or (r.payload.get("extraction_result_id") is None and r.created_at < cutoff)
    ]
    if entries:
        session.execute(delete(ReviewQueueRecord).where(ReviewQueueRecord.id.in_(entries)))
    if ids:
        session.execute(delete(LabelledExampleRecord).where(LabelledExampleRecord.extraction_result_id.in_(ids)))
        session.execute(delete(PageOriginalRecord).where(PageOriginalRecord.extraction_result_id.in_(ids)))
        session.execute(delete(ExtractionResultRecord).where(ExtractionResultRecord.id.in_(ids)))
    if batches:
        session.execute(delete(BatchDocumentRecord).where(BatchDocumentRecord.batch_id.in_(batches)))
        session.execute(delete(BatchRecord).where(BatchRecord.id.in_(batches)))
    return len(ids) + len(batches)


def _audit(session, cutoff: datetime, apply: bool) -> int:
    due = len(session.scalars(select(AuditEventRecord.id).where(AuditEventRecord.at < cutoff)).all())
    if apply and due:
        # The one path that removes events. It needs ownership of the table, and the trigger is back before the commit.
        session.execute(text("ALTER TABLE audit_events DISABLE TRIGGER audit_events_no_change"))
        session.execute(delete(AuditEventRecord).where(AuditEventRecord.at < cutoff))
        session.execute(text("ALTER TABLE audit_events ENABLE TRIGGER audit_events_no_change"))
    return due


DATABASE_CATEGORIES = (("uploads", _uploads), ("page_originals", _page_originals), ("page_images", _page_images),
                       ("ocr_evidence", _ocr_evidence), ("records", _records), ("audit", _audit))


def _old_backups(directory: str, cutoff: datetime) -> list[Path]:
    root = Path(directory)
    if not directory or not root.is_dir():
        return []
    return sorted(
        p for p in root.iterdir()
        if p.is_file() and p.suffix.lower() in BACKUP_SUFFIXES and datetime.fromtimestamp(p.stat().st_mtime, timezone.utc) < cutoff
    )


def run(policy: Policy, apply: bool = False, actor: str = audit.SYSTEM, now: Optional[datetime] = None) -> dict[str, int]:
    """Items due per configured category; with `apply`, also removes them."""
    if apply and not policy.approved:
        raise NotApprovedError("the policy has no approved_by and approved_on (a date not in the future): nothing was deleted")
    now = now or datetime.now(timezone.utc)
    counts: dict[str, int] = {}
    with SessionLocal() as session:
        for name, category in DATABASE_CATEGORIES:
            days = getattr(policy.days, name)
            if days is not None:
                counts[name] = category(session, now - timedelta(days=days), apply)
        backups = _old_backups(policy.backups_dir, now - timedelta(days=policy.days.backups)) if policy.days.backups else []
        if policy.days.backups:
            counts["backups"] = len(backups)
        if apply:
            audit.record(session, "deletion.retention", actor, approved_by=policy.approved_by, approved_on=policy.approved_on.isoformat(),
                         days=policy.days.model_dump(exclude_none=True), deleted=counts)
            session.commit()
        else:
            session.rollback()
    if apply:
        for path in backups:
            path.unlink()
        clear_trust_cache()
    return counts
