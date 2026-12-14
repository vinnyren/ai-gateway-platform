"""compliance checklist and real-name submissions

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-14 01:00:00

合规确认单（每项一行签字，撤销即删）与实名提交（证件号只存脱敏、HMAC 摘要和主密钥密文）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

subject_type = postgresql.ENUM("individual", "enterprise", name="kyc_subject_type")
submission_status = postgresql.ENUM("pending", "verified", "rejected", name="kyc_submission_status")


def upgrade() -> None:
    op.create_table(
        "compliance_signoff",
        sa.Column("item", sa.String(length=50), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=False),
        sa.Column("value", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), server_default="", nullable=False),
        sa.Column("signed_by", sa.String(length=255), nullable=False),
        sa.Column(
            "signed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("item"),
    )
    op.create_table(
        "kyc_submission",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("subject_type", subject_type, nullable=False),
        sa.Column("subject_name", sa.String(length=100), nullable=False),
        sa.Column("legal_rep_name", sa.String(length=50), nullable=True),
        sa.Column("id_masked", sa.String(length=32), nullable=False),
        sa.Column("id_digest", sa.String(length=64), nullable=False),
        sa.Column("id_kek", sa.String(length=32), nullable=False),
        sa.Column("id_sealed", sa.LargeBinary(), nullable=False),
        sa.Column("status", submission_status, nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_ref", sa.String(length=100), server_default="", nullable=False),
        sa.Column("reason", sa.String(length=200), server_default="", nullable=False),
        sa.Column("submitted_by", sa.String(length=255), nullable=False),
        sa.Column("decided_by", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_kyc_submission_verified_digest",
        "kyc_submission",
        ["id_digest"],
        unique=True,
        postgresql_where=sa.text("status = 'verified'"),
    )
    op.create_index(
        "uq_kyc_submission_org_pending",
        "kyc_submission",
        ["customer_org_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_kyc_submission_org_created", "kyc_submission", ["customer_org_id", "created_at"]
    )
    op.create_index("ix_kyc_submission_status_created", "kyc_submission", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("kyc_submission")
    op.drop_table("compliance_signoff")
    submission_status.drop(op.get_bind(), checkfirst=True)
    subject_type.drop(op.get_bind(), checkfirst=True)
