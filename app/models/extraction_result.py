from datetime import datetime

from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ExtractionResultRecord(Base):
    """
    A standalone log entry for one extraction run. Unlike TemplateRecord,
    this has no versioning semantics of its own - no uniqueness constraint,
    nothing ever supersedes a row here. It just records what happened, when,
    against which template version.
    """

    __tablename__ = "extraction_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    template_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    overall_status: Mapped[str] = mapped_column(String, nullable=False)
    owner: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)  # who uploaded (app/modules/auth.py)
    # False when the page was read by the page engines with no template that matched it (template_id is then the base schema's id).
    template_matched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    fields: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # A review-sized JPEG render of the page this ran against, so Module 9's
    # reviewer sees the actual document. Nullable - rows predating this
    # column, and any caller that doesn't supply one, simply have no preview.
    page_image: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    # What was measured about the page and which image the page engines were shown: orientation, quality measurements and advisory flags,
    # VLM input mode (app/modules/page_prep.py). Small JSON; None for rows that predate it.
    page_meta: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # The stored page's OCR words for the review evidence (app/modules/evidence.py). Deferred: large, and only that module reads it.
    page_words: Mapped[Optional[dict]] = mapped_column(JSONB(none_as_null=True), nullable=True, deferred=True)


class PageOriginalRecord(Base):
    """
    The page as it was ingested, before any orientation fix or preprocessing, kept for audit. Its own table (one row per result, deleted with
    it by the database) so these bytes are never loaded along with a result row.
    """

    __tablename__ = "page_originals"

    extraction_result_id: Mapped[int] = mapped_column(Integer, ForeignKey("extraction_results.id", ondelete="CASCADE"), primary_key=True)
    image: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    media_type: Mapped[str] = mapped_column(String, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)  # of the stored image
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    source_width: Mapped[int] = mapped_column(Integer, nullable=False)  # of the page as ingested
    source_height: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String, nullable=False)  # of the page as ingested
