"""content moderation: events, keyword terms, freeze bookkeeping

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-14 00:00:00

内容安全（方案 5.12）：网关命中事件（不含正文）、运营维护的关键词表；客户组织记录最近一次
解除冻结的时间，之前的命中不再计入自动冻结。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "customer_org",
        sa.Column("moderation_cleared_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "moderation_event",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("call_id", sa.String(length=128), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("token_id", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("stage", sa.String(length=10), nullable=False),
        sa.Column("labels", postgresql.ARRAY(sa.String(length=64)), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("stage IN ('input', 'output')", name="moderation_event_stage_valid"),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_moderation_event_org_occurred",
        "moderation_event",
        ["customer_org_id", "occurred_at"],
    )
    op.create_table(
        "moderation_term",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("term", sa.String(length=200), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("term"),
    )


def downgrade() -> None:
    op.drop_table("moderation_term")
    op.drop_index("ix_moderation_event_org_occurred", table_name="moderation_event")
    op.drop_table("moderation_event")
    op.drop_column("customer_org", "moderation_cleared_at")
