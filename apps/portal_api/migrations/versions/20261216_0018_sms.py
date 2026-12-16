"""sms: contact phone, outbox/send log, phone verification, counters and blacklist

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-16 02:00:00

白牌交付（方案 5.14）：客户组织联系手机经短信验证码验证；出账、逾期停用、违规冻结等通知
经发件箱由 send-sms 任务投递（gw_sms，sms4j 的 Python 移植）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("customer_org", sa.Column("contact_phone", sa.String(20), nullable=True))
    op.add_column(
        "customer_org",
        sa.Column("contact_phone_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "sms_message",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_org_id", sa.Uuid(), sa.ForeignKey("customer_org.id"), nullable=True),
        sa.Column("template", sa.String(50), nullable=False),
        sa.Column("phone", sa.String(20), nullable=True),
        sa.Column("phone_masked", sa.String(20), nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("config_id", sa.String(64), nullable=True),
        sa.Column("result_code", sa.String(100), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_sms_message_pending",
        "sms_message",
        ["next_attempt_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_sms_message_org", "sms_message", ["customer_org_id", "created_at"])
    op.create_table(
        "phone_verification",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_org_id", sa.Uuid(), sa.ForeignKey("customer_org.id"), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("code_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_phone_verification_org", "phone_verification", ["customer_org_id", "created_at"]
    )
    op.create_table(
        "sms_counter",
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column("value", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "sms_set_member",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", sa.String(50), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("sms_set_member")
    op.drop_table("sms_counter")
    op.drop_index("ix_phone_verification_org", table_name="phone_verification")
    op.drop_table("phone_verification")
    op.drop_index("ix_sms_message_org", table_name="sms_message")
    op.drop_index("ix_sms_message_pending", table_name="sms_message")
    op.drop_table("sms_message")
    op.drop_column("customer_org", "contact_phone_verified_at")
    op.drop_column("customer_org", "contact_phone")
