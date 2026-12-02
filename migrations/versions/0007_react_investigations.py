"""Add bounded ReAct investigations.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def _schema(name: str) -> str | None:
    return None if op.get_bind().dialect.name == "sqlite" else name


def upgrade() -> None:
    meta = _schema("meta")
    core = _schema("core")
    with op.batch_alter_table("analysis_job", schema=meta) as batch:
        batch.create_unique_constraint(
            "analysis_job_project_id_id_input_id_key",
            ["project_id", "id", "input_id"],
        )
    with op.batch_alter_table("publication", schema=meta) as batch:
        batch.create_unique_constraint(
            "publication_project_id_id_key", ["project_id", "id"]
        )
        batch.create_unique_constraint(
            "publication_project_id_id_input_id_key",
            ["project_id", "id", "input_id"],
        )
    op.create_table(
        "investigation",
        sa.Column(
            "id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True
        ),
        sa.Column(
            "project_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column(
            "publication_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column(
            "input_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column(
            "job_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column(
            "base_publication_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite")
        ),
        sa.Column("investigation_kind", sa.String(30), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("target_kind", sa.String(30)),
        sa.Column("target_key", sa.String(1000)),
        sa.Column("status", sa.String(30), nullable=False, server_default="queued"),
        sa.Column("policy_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("model_config_hash", sa.String(64), nullable=False),
        sa.Column("budget", sa.JSON(), nullable=False),
        sa.Column(
            "result_artifact_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite")
        ),
        sa.Column("result_sha256", sa.String(64)),
        sa.Column("stop_reason", sa.JSON()),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "investigation_kind IN ('question', 'gap', 'refinement', 'impact', 'remediation')"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed', 'cancelled', 'exhausted')"
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            [f"{meta + '.' if meta else ''}project.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "publication_id", "input_id"],
            [
                f"{meta + '.' if meta else ''}publication.project_id",
                f"{meta + '.' if meta else ''}publication.id",
                f"{meta + '.' if meta else ''}publication.input_id",
            ],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["input_id"],
            [f"{meta + '.' if meta else ''}analysis_input.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "job_id", "input_id"],
            [
                f"{meta + '.' if meta else ''}analysis_job.project_id",
                f"{meta + '.' if meta else ''}analysis_job.id",
                f"{meta + '.' if meta else ''}analysis_job.input_id",
            ],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "base_publication_id"],
            [
                f"{meta + '.' if meta else ''}publication.project_id",
                f"{meta + '.' if meta else ''}publication.id",
            ],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["result_artifact_id"],
            [f"{core + '.' if core else ''}artifact.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("job_id"),
        schema=meta,
    )
    op.create_index(
        "investigation_project_created_idx",
        "investigation",
        ["project_id", "created_at", "id"],
        schema=meta,
    )
    op.create_table(
        "investigation_step",
        sa.Column(
            "id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True
        ),
        sa.Column(
            "investigation_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("model_run_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite")),
        sa.Column("action_kind", sa.String(20), nullable=False),
        sa.Column("rationale_summary", sa.String(500)),
        sa.Column("tool_name", sa.String(80)),
        sa.Column("arguments", sa.JSON()),
        sa.Column("arguments_sha256", sa.String(64)),
        sa.Column(
            "observation_artifact_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
        ),
        sa.Column("observation_sha256", sa.String(64)),
        sa.Column("item_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("action_kind IN ('tool', 'final')"),
        sa.ForeignKeyConstraint(
            ["investigation_id"],
            [f"{meta + '.' if meta else ''}investigation.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_run_id"],
            [f"{core + '.' if core else ''}model_run.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["observation_artifact_id"],
            [f"{core + '.' if core else ''}artifact.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("investigation_id", "sequence"),
        schema=core,
    )
    op.create_index(
        "investigation_step_lookup_idx",
        "investigation_step",
        ["investigation_id", "sequence"],
        schema=core,
    )
    op.create_table(
        "investigation_claim",
        sa.Column(
            "id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True
        ),
        sa.Column(
            "investigation_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("claim_kind", sa.String(80), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("statement_hash", sa.String(64), nullable=False),
        sa.Column("support_level", sa.String(20), nullable=False),
        sa.Column("fact_keys", sa.JSON(), nullable=False),
        sa.Column("relation_keys", sa.JSON(), nullable=False),
        sa.Column("counter_evidence_ids", sa.JSON(), nullable=False),
        sa.Column("limitations", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "support_level IN ('supported', 'possible', 'unknown', 'contradicted')"
        ),
        sa.ForeignKeyConstraint(
            ["investigation_id"],
            [f"{meta + '.' if meta else ''}investigation.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("investigation_id", "sequence"),
        schema=core,
    )
    op.create_index(
        "investigation_claim_lookup_idx",
        "investigation_claim",
        ["investigation_id", "sequence"],
        schema=core,
    )
    op.create_table(
        "investigation_claim_evidence",
        sa.Column(
            "claim_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            primary_key=True,
        ),
        sa.Column(
            "evidence_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            primary_key=True,
        ),
        sa.ForeignKeyConstraint(
            ["claim_id"],
            [f"{core + '.' if core else ''}investigation_claim.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id"],
            [f"{core + '.' if core else ''}evidence.id"],
            ondelete="RESTRICT",
        ),
        schema=core,
    )


def downgrade() -> None:
    core = _schema("core")
    meta = _schema("meta")
    op.drop_table("investigation_claim_evidence", schema=core)
    op.drop_index(
        "investigation_claim_lookup_idx", table_name="investigation_claim", schema=core
    )
    op.drop_table("investigation_claim", schema=core)
    op.drop_index(
        "investigation_step_lookup_idx", table_name="investigation_step", schema=core
    )
    op.drop_table("investigation_step", schema=core)
    op.drop_index(
        "investigation_project_created_idx", table_name="investigation", schema=meta
    )
    op.drop_table("investigation", schema=meta)
    with op.batch_alter_table("publication", schema=meta) as batch:
        batch.drop_constraint("publication_project_id_id_input_id_key", type_="unique")
        batch.drop_constraint("publication_project_id_id_key", type_="unique")
    with op.batch_alter_table("analysis_job", schema=meta) as batch:
        batch.drop_constraint("analysis_job_project_id_id_input_id_key", type_="unique")
