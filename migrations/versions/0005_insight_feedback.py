"""Add persistent insight feedback and append-only events.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from a_system.models import IdType, JsonType
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = None if op.get_bind().dialect.name == "sqlite" else "meta"
    project_ref = "project.id" if schema is None else "meta.project.id"
    issue_ref = "insight_issue.id" if schema is None else "meta.insight_issue.id"
    op.create_table(
        "insight_issue",
        sa.Column("id", IdType, primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            IdType,
            sa.ForeignKey(project_ref, ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target_kind", sa.String(30), nullable=False),
        sa.Column("source_target_id", IdType, nullable=False),
        sa.Column("target_stable_key", sa.String(1000), nullable=False),
        sa.Column("source_publication_sequence", sa.BigInteger(), nullable=False),
        sa.Column("source_claim_hash", sa.String(64), nullable=False),
        sa.Column("source_snapshot", JsonType, nullable=False),
        sa.Column("status", sa.String(20), server_default="open", nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("resolved_by", sa.String(200)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "project_id",
            "target_stable_key",
            "source_claim_hash",
            name="insight_issue_project_target_claim_key",
        ),
        sa.CheckConstraint(
            "target_kind IN ('flow', 'data_object')",
            name="insight_issue_target_kind_check",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'resolved')", name="insight_issue_status_check"
        ),
        sa.CheckConstraint("revision >= 1", name="insight_issue_revision_check"),
        schema=schema,
    )
    op.create_index(
        "insight_issue_project_status_idx",
        "insight_issue",
        ["project_id", "status", "updated_at"],
        schema=schema,
    )
    op.create_table(
        "insight_issue_event",
        sa.Column("id", IdType, primary_key=True, autoincrement=True),
        sa.Column(
            "issue_id",
            IdType,
            sa.ForeignKey(issue_ref, ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_kind", sa.String(20), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("actor", sa.String(200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_kind IN ('reported', 'commented', 'resolved', 'reopened')",
            name="insight_issue_event_kind_check",
        ),
        schema=schema,
    )
    op.create_index(
        "insight_issue_event_issue_idx",
        "insight_issue_event",
        ["issue_id", "created_at", "id"],
        schema=schema,
    )


def downgrade() -> None:
    schema = None if op.get_bind().dialect.name == "sqlite" else "meta"
    op.drop_index(
        "insight_issue_event_issue_idx",
        table_name="insight_issue_event",
        schema=schema,
    )
    op.drop_table("insight_issue_event", schema=schema)
    op.drop_index(
        "insight_issue_project_status_idx",
        table_name="insight_issue",
        schema=schema,
    )
    op.drop_table("insight_issue", schema=schema)
