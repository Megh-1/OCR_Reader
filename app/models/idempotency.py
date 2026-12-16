from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class IdempotencyKeyRecord(Base):
    """
    An Idempotency-Key a caller sent with POST /api/v1/awbs, and the AWB it created. Unique per owner, so a retry finds
    the first AWB and two clients may use the same key. Written in the same transaction as the AWB's batch and document
    rows: either all exist or none. Goes when its batch goes (ON DELETE CASCADE), so retention needs no extra step; a key
    replayed after that creates a new AWB.
    """

    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("owner", "key", name="uq_idempotency_keys_owner_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner: Mapped[str] = mapped_column(String, nullable=False)  # Principal.owner, e.g. "client:acme"
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256 of type_hint + the file's bytes
    batch_id: Mapped[str] = mapped_column(String, ForeignKey("batches.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
