"""usage record

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13 22:00:00

客户组织调用的结算记录（方案 5.5），portal_worker 写入，结算幂等键唯一。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usage_record",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("settle_key", sa.String(length=200), nullable=False),
        sa.Column("call_id", sa.String(length=200), nullable=False),
        sa.Column("hold_id", sa.String(length=64), nullable=True),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("token_id", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("channel_id", sa.String(length=200), nullable=False),
        sa.Column("usage", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("usage_source", sa.String(length=20), nullable=False),
        sa.Column("succeeded", sa.Boolean(), nullable=False),
        sa.Column("price_version", sa.Integer(), nullable=True),
        sa.Column("price_tier", sa.String(length=50), nullable=False),
        sa.Column("unpriced", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("bill_micros", sa.BigInteger(), nullable=False),
        sa.Column("cost_micros", sa.BigInteger(), nullable=True),
        sa.Column("response_cost_micros", sa.BigInteger(), nullable=True),
        sa.Column("ledger_txn_id", sa.Uuid(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("bill_micros >= 0", name="usage_record_bill_non_negative"),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.ForeignKeyConstraint(["ledger_txn_id"], ["ledger_txn.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("settle_key"),
    )
    op.create_index(
        "ix_usage_record_org_occurred",
        "usage_record",
        ["customer_org_id", "occurred_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_usage_record_org_occurred", table_name="usage_record")
    op.drop_table("usage_record")
