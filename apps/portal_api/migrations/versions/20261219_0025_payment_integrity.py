"""套餐购买操作号、按实收退款、退款调度与待回收凭证。

旧支付单实收为空时沿用下单额。升级或降级若存在违反目标约束的单据，事务失败并保留
原状，需核实差额，不能改写实际退款额以迁就旧约束。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _refund_limit(amount: str) -> None:
    op.drop_constraint("payment_order_refund_bounded", "payment_order", type_="check")
    op.create_check_constraint(
        "payment_order_refund_bounded",
        "payment_order",
        f"refunded_micros >= 0 AND refunded_micros <= {amount}",
    )


def upgrade() -> None:
    _refund_limit("COALESCE(paid_amount_micros, amount_micros)")
    op.add_column("plan_subscription", sa.Column("purchase_key", sa.String(128)))
    op.create_unique_constraint(
        "plan_subscription_org_key", "plan_subscription", ["customer_org_id", "purchase_key"]
    )
    op.add_column("refund_order", sa.Column("last_attempted_at", sa.DateTime(timezone=True)))
    op.add_column("refund_order", sa.Column("next_attempt_at", sa.DateTime(timezone=True)))
    op.create_index("ix_refund_order_completed", "refund_order", ["completed_at"])
    op.create_index("ix_refund_order_retry", "refund_order", ["status", "next_attempt_at"])
    op.create_table(
        "pending_voucher",
        sa.Column("key", sa.String(300), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_pending_voucher_created_at", "pending_voucher", ["created_at"])


def downgrade() -> None:
    _refund_limit("amount_micros")
    op.drop_table("pending_voucher")
    op.drop_index("ix_refund_order_retry", "refund_order")
    op.drop_index("ix_refund_order_completed", "refund_order")
    op.drop_column("refund_order", "next_attempt_at")
    op.drop_column("refund_order", "last_attempted_at")
    op.drop_constraint("plan_subscription_org_key", "plan_subscription", type_="unique")
    op.drop_column("plan_subscription", "purchase_key")
