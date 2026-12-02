"""Add database capture and worker heartbeat state.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from a_system.models import IdType, JsonType
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _schema(name: str) -> str | None:
    return None if op.get_bind().dialect.name == "sqlite" else name


def _has_table(name: str, schema: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name, schema=_schema(schema))


def upgrade() -> None:
    if not _has_table("db_capture", "core"):
        op.create_table(
            "db_capture",
            sa.Column("id", IdType, autoincrement=True, nullable=False),
            sa.Column("input_id", IdType, nullable=False),
            sa.Column("connection_id", IdType, nullable=False),
            sa.Column("status", sa.String(length=40), nullable=False),
            sa.Column("database_version", sa.Text(), nullable=True),
            sa.Column("scope", JsonType, nullable=False),
            sa.Column("completeness", JsonType, nullable=False),
            sa.Column("raw_artifact_id", IdType, nullable=True),
            sa.Column("fingerprint", sa.String(length=64), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(
                ["connection_id"], ["meta.db_connection.id"], ondelete="RESTRICT"
            ),
            sa.ForeignKeyConstraint(
                ["input_id"], ["meta.analysis_input.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["raw_artifact_id"], ["core.artifact.id"], ondelete="RESTRICT"
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("input_id", "connection_id"),
            schema="core",
        )

    if not _has_table("worker_heartbeat", "meta"):
        op.create_table(
            "worker_heartbeat",
            sa.Column("worker_id", sa.String(length=200), nullable=False),
            sa.Column("version", sa.String(length=50), nullable=False),
            sa.Column("capabilities", JsonType, nullable=False),
            sa.Column("current_job_id", IdType, nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["current_job_id"], ["meta.analysis_job.id"], ondelete="SET NULL"
            ),
            sa.PrimaryKeyConstraint("worker_id"),
            schema="meta",
        )


def downgrade() -> None:
    if _has_table("worker_heartbeat", "meta"):
        op.drop_table("worker_heartbeat", schema="meta")
    if _has_table("db_capture", "core"):
        op.drop_table("db_capture", schema="core")
