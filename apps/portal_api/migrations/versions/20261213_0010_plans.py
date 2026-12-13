"""plans, entitlement buckets, token limits

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-13 23:00:00

套餐（方案 5.7）：套餐定义经审批发布后不可改（只能下架）；客户组织购买后生成一份订阅与其额度桶。
令牌限额落在 api_token；usage_record 记下套餐桶用量与令牌消费所属的自然日，供 Valkey 计数重建。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 枚举值只增不删：降级时保留 plan_purchase（没有交易引用它即无害）
    op.execute("ALTER TYPE ledger_txn_kind ADD VALUE IF NOT EXISTS 'plan_purchase'")
    op.create_table(
        "plan",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("price_micros", sa.BigInteger(), nullable=False),
        sa.Column("duration_days", sa.Integer(), nullable=False),
        sa.Column("buckets", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("price_micros >= 0", name="plan_price_non_negative"),
        sa.CheckConstraint("duration_days > 0", name="plan_duration_positive"),
        sa.CheckConstraint("status IN ('active', 'retired')", name="plan_status_valid"),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )
    op.create_table(
        "plan_subscription",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("price_micros", sa.BigInteger(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ledger_txn_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("expires_at > starts_at", name="plan_subscription_period_valid"),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.ForeignKeyConstraint(["plan_id"], ["plan.id"]),
        sa.ForeignKeyConstraint(["ledger_txn_id"], ["ledger_txn.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_plan_subscription_org_expires",
        "plan_subscription",
        ["customer_org_id", "expires_at"],
        unique=False,
    )
    op.create_table(
        "entitlement_bucket",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("models", postgresql.ARRAY(sa.String(length=200)), nullable=False),
        sa.Column("unit", sa.String(length=20), nullable=False),
        sa.Column("limit_value", sa.BigInteger(), nullable=False),
        sa.Column("window", sa.String(length=20), nullable=False),
        sa.CheckConstraint("limit_value > 0", name="entitlement_bucket_limit_positive"),
        sa.ForeignKeyConstraint(["subscription_id"], ["plan_subscription.id"]),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("subscription_id", "position"),
    )
    for column in ("limit_daily_micros", "limit_monthly_micros", "limit_total_micros"):
        op.add_column("api_token", sa.Column(column, sa.BigInteger(), nullable=True))
        op.create_check_constraint(f"api_token_{column}_positive", "api_token", f"{column} > 0")
    op.add_column("usage_record", sa.Column("plan_bucket_id", sa.Uuid(), nullable=True))
    op.add_column("usage_record", sa.Column("plan_field", sa.String(length=20), nullable=True))
    op.add_column(
        "usage_record",
        sa.Column("plan_units", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("usage_record", sa.Column("spend_day", sa.Date(), nullable=True))
    op.create_foreign_key(
        "usage_record_plan_bucket_id_fkey",
        "usage_record",
        "entitlement_bucket",
        ["plan_bucket_id"],
        ["id"],
    )
    op.create_index("ix_usage_record_plan_bucket", "usage_record", ["plan_bucket_id", "plan_field"])
    op.create_index("ix_usage_record_token_day", "usage_record", ["token_id", "spend_day"])


def downgrade() -> None:
    op.drop_index("ix_usage_record_token_day", table_name="usage_record")
    op.drop_index("ix_usage_record_plan_bucket", table_name="usage_record")
    op.drop_constraint("usage_record_plan_bucket_id_fkey", "usage_record", type_="foreignkey")
    for column in ("spend_day", "plan_units", "plan_field", "plan_bucket_id"):
        op.drop_column("usage_record", column)
    for column in ("limit_daily_micros", "limit_monthly_micros", "limit_total_micros"):
        op.drop_constraint(f"api_token_{column}_positive", "api_token", type_="check")
        op.drop_column("api_token", column)
    op.drop_table("entitlement_bucket")
    op.drop_index("ix_plan_subscription_org_expires", table_name="plan_subscription")
    op.drop_table("plan_subscription")
    op.drop_table("plan")
