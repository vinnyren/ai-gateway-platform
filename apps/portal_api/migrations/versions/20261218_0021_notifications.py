"""customer_notification, email_message, member.email

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-18 09:00:00

出账、逾期停用、违规冻结的通知除短信外，再写一条站内信、排一封通知邮件（方案 5.9、5.14）。
邮件发给组织管理员在 customer realm 已验证的邮箱：登录时从令牌同步到 member.email。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("member", sa.Column("email", sa.String(320), nullable=True))
    op.add_column(
        "member",
        sa.Column("notifications_read_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "customer_notification",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_org_id", sa.Uuid(), sa.ForeignKey("customer_org.id"), nullable=False),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_customer_notification_org", "customer_notification", ["customer_org_id", "created_at"]
    )
    op.create_table(
        "email_message",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_org_id", sa.Uuid(), sa.ForeignKey("customer_org.id"), nullable=False),
        sa.Column(
            "notification_id",
            sa.Uuid(),
            sa.ForeignKey("customer_notification.id"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column(
            "recipients_masked",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "done_recipients",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "refused_masked",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_email_message_pending",
        "email_message",
        ["next_attempt_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_email_message_org", "email_message", ["customer_org_id", "created_at"])


def downgrade() -> None:
    op.drop_table("email_message")
    op.drop_table("customer_notification")
    op.drop_column("member", "notifications_read_at")
    op.drop_column("member", "email")
