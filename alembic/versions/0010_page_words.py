"""the stored page's OCR words, read once and reused for the review evidence

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("extraction_results", sa.Column("page_words", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("extraction_results", "page_words")
