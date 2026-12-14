"""page measurements on a result, and the untouched original page in its own table

extraction_results.page_meta: what was measured about the page and which image the page engines were shown (orientation, quality measurements and
advisory flags, VLM input mode). Small JSON; rows that predate this have none.

page_originals: the page as ingested, before any orientation fix or preprocessing, kept for audit. A table of its own (one row per result, deleted with
the result) rather than a column, so the bytes are never loaded along with a result row: SQLAlchemy loads every column of a row it fetches by key.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-14
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("extraction_results", sa.Column("page_meta", postgresql.JSONB(), nullable=True))
    op.create_table(
        "page_originals",
        sa.Column("extraction_result_id", sa.Integer(), sa.ForeignKey("extraction_results.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("media_type", sa.String(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),  # of the stored image
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("source_width", sa.Integer(), nullable=False),  # of the page as ingested (differs when the stored copy was downscaled)
        sa.Column("source_height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),  # of the page as ingested, so an audit can match it to a file
    )


def downgrade() -> None:
    op.drop_table("page_originals")
    op.drop_column("extraction_results", "page_meta")
