"""idempotency keys for POST /api/v1/awbs

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner", sa.String(), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("batch_id", sa.String(), sa.ForeignKey("batches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        # The guarantee itself: two requests racing with one key cannot both create an AWB.
        sa.UniqueConstraint("owner", "key", name="uq_idempotency_keys_owner_key"),
    )
    op.create_index("ix_idempotency_keys_batch_id", "idempotency_keys", ["batch_id"])


def downgrade() -> None:
    op.drop_index("ix_idempotency_keys_batch_id", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")
