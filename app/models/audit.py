from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AuditEventRecord(Base):
    """One thing somebody (or the system) did. Append-only: the database refuses UPDATE and DELETE (migration 0012)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String, nullable=False, index=True)  # user:<name> | client:<name> | cli:<os user> | system
    action: Mapped[str] = mapped_column(String, nullable=False, index=True)
    # No foreign keys: an event must outlive the document it is about.
    result_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    batch_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False)
