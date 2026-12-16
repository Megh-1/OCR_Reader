"""
The audit trail: who uploaded, extracted, approved, corrected, exported, deleted and administered, and when.

An event is added to the same database session as the change it describes, so both are committed or neither is. Events hold the
previous and new value of a correction, which makes the table as confidential as the documents: it is read by administrators only
(GET /audit) and nothing here writes a field value to the application log.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.db import SessionLocal
from app.models.audit import AuditEventRecord

router = APIRouter()

SYSTEM = "system"


def record(session, action: str, actor: str, *, result_id: Optional[int] = None, batch_id: Optional[str] = None, **details) -> None:
    """Add one event to `session`. The caller commits."""
    session.add(AuditEventRecord(
        at=datetime.now(timezone.utc), actor=actor, action=action, result_id=result_id, batch_id=batch_id, details=details,
    ))


def record_now(action: str, actor: str, **kwargs) -> None:
    """For something with no database change of its own (an export, a refused request)."""
    with SessionLocal() as session:
        record(session, action, actor, **kwargs)
        session.commit()


def file_facts(data: bytes) -> dict:
    """Enough to say which file was uploaded, without keeping any of it."""
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


class AuditEvent(BaseModel):
    id: int
    at: datetime
    actor: str
    action: str
    result_id: Optional[int] = None
    batch_id: Optional[str] = None
    details: dict


@router.get("/audit", response_model=list[AuditEvent])
def list_audit_events(
    limit: int = Query(100, ge=1, le=1000), before_id: Optional[int] = None, action: Optional[str] = None, actor: Optional[str] = None,
    result_id: Optional[int] = None, batch_id: Optional[str] = None,
) -> list[AuditEvent]:
    """Newest first; page back with before_id."""
    query = select(AuditEventRecord).order_by(AuditEventRecord.id.desc()).limit(limit)
    if before_id is not None:
        query = query.where(AuditEventRecord.id < before_id)
    for column, wanted in ((AuditEventRecord.action, action), (AuditEventRecord.actor, actor),
                           (AuditEventRecord.result_id, result_id), (AuditEventRecord.batch_id, batch_id)):
        if wanted is not None:
            query = query.where(column == wanted)
    with SessionLocal() as session:
        return [AuditEvent.model_validate(row, from_attributes=True) for row in session.scalars(query)]
