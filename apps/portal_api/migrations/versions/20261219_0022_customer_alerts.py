"""customer_org 余额与授信提醒状态、plan_subscription 到期提醒

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-19 09:00:00

notify-alerts 任务按阈值提醒客户组织：余额不足、授信将用尽、套餐将到期（方案 5.14）。
每种提醒跌破阈值时只发一次，记下时间；回到阈值以上清空，下次跌破再发。
low_balance_threshold_micros 为组织管理员自设的余额提醒阈值：空表示用平台默认，0 表示不提醒。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "customer_org", sa.Column("low_balance_threshold_micros", sa.BigInteger(), nullable=True)
    )
    op.create_check_constraint(
        "low_balance_threshold_non_negative",
        "customer_org",
        "low_balance_threshold_micros IS NULL OR low_balance_threshold_micros >= 0",
    )
    op.add_column(
        "customer_org",
        sa.Column("low_balance_alerted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "customer_org", sa.Column("credit_alerted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "plan_subscription",
        sa.Column("expiry_notified_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("plan_subscription", "expiry_notified_at")
    op.drop_column("customer_org", "credit_alerted_at")
    op.drop_column("customer_org", "low_balance_alerted_at")
    op.drop_constraint("low_balance_threshold_non_negative", "customer_org", type_="check")
    op.drop_column("customer_org", "low_balance_threshold_micros")
