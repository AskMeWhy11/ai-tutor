"""Store global and per-case prompt documents in PostgreSQL."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0001_prompt_documents"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "prompt_documents",
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("scope_key", sa.Text(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("scope", "scope_key"),
        sa.CheckConstraint(
            "(scope = 'global' AND scope_key = '') OR (scope = 'case' AND scope_key <> '')",
            name="prompt_document_scope",
        ),
        sa.CheckConstraint("jsonb_typeof(payload) = 'object'", name="prompt_document_object"),
    )


def downgrade() -> None:
    op.drop_table("prompt_documents")
