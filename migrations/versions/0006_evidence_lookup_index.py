"""Add the evidence lookup index.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = None if op.get_bind().dialect.name == "sqlite" else "core"
    op.create_index(
        "evidence_lookup_idx",
        "evidence",
        ["input_id", "evidence_kind", "artifact_id", "excerpt_sha256"],
        unique=False,
        schema=schema,
    )


def downgrade() -> None:
    schema = None if op.get_bind().dialect.name == "sqlite" else "core"
    op.drop_index(
        "evidence_lookup_idx",
        table_name="evidence",
        schema=schema,
    )
