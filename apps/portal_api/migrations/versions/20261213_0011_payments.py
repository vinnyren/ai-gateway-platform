"""payments, redeem codes, refunds

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-14 00:00:00

资金入口（方案 5.8、7.3）：支付单（线上支付与对公转账）、兑换码批次与码（只存哈希）、退款单。
账本新增客户组织科目「退款中」（org_refunding），交易类型新增 refund。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ORG_CODES_OLD = "('org_paid', 'org_gifted', 'org_receivable')"
_ORG_CODES = "('org_paid', 'org_gifted', 'org_receivable', 'org_refunding')"


def _scope(codes: str) -> None:
    op.drop_constraint("ledger_account_org_scope", "ledger_account", type_="check")
    op.create_check_constraint(
        "ledger_account_org_scope",
        "ledger_account",
        f"(code IN {codes}) = (customer_org_id IS NOT NULL)",
    )


def _created_at() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def upgrade() -> None:
    op.execute("ALTER TYPE ledger_txn_kind ADD VALUE IF NOT EXISTS 'refund'")
    _scope(_ORG_CODES)
    op.create_table(
        "payment_order",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("out_trade_no", sa.String(length=64), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("provider_trade_no", sa.String(length=128), nullable=True),
        sa.Column("paid_amount_micros", sa.BigInteger(), nullable=True),
        sa.Column("refunded_micros", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("voucher_key", sa.String(length=300), nullable=True),
        sa.Column("payer_note", sa.Text(), nullable=True),
        sa.Column("ledger_txn_id", sa.Uuid(), nullable=True),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.String(length=200), nullable=False),
        _created_at(),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_queried_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount_micros > 0 AND amount_micros % 10000 = 0", name="payment_order_amount_valid"
        ),
        sa.CheckConstraint(
            "channel IN ('alipay', 'wechat', 'bank_transfer', 'sandbox')",
            name="payment_order_channel_valid",
        ),
        sa.CheckConstraint(
            "status IN ('created', 'submitted', 'paid', 'credited', 'suspended', 'closed',"
            " 'rejected')",
            name="payment_order_status_valid",
        ),
        sa.CheckConstraint(
            "refunded_micros >= 0 AND refunded_micros <= amount_micros",
            name="payment_order_refund_bounded",
        ),
        sa.CheckConstraint(
            "(status = 'credited') = (ledger_txn_id IS NOT NULL)",
            name="payment_order_credited_has_txn",
        ),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.ForeignKeyConstraint(["ledger_txn_id"], ["ledger_txn.id"]),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("out_trade_no"),
        sa.UniqueConstraint("channel", "provider_trade_no", name="payment_order_provider_trade"),
        sa.UniqueConstraint("ledger_txn_id"),
    )
    op.create_index("ix_payment_order_status_created", "payment_order", ["status", "created_at"])
    op.create_index(
        "ix_payment_order_org_created", "payment_order", ["customer_org_id", "created_at"]
    )
    op.create_table(
        "redeem_batch",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("fund_nature", sa.String(length=10), nullable=False),
        sa.Column("face_value_micros", sa.BigInteger(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("memo", sa.String(length=500), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exported_by", sa.String(length=200), nullable=True),
        _created_at(),
        sa.CheckConstraint("fund_nature IN ('paid', 'gifted')", name="redeem_batch_nature_valid"),
        sa.CheckConstraint("face_value_micros > 0", name="redeem_batch_face_positive"),
        sa.CheckConstraint("quantity BETWEEN 1 AND 10000", name="redeem_batch_quantity_valid"),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "redeem_code",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("used_by_org", sa.Uuid(), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ledger_txn_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "(used_at IS NULL) = (used_by_org IS NULL)"
            " AND (used_at IS NULL) = (ledger_txn_id IS NULL)",
            name="redeem_code_use_consistent",
        ),
        sa.ForeignKeyConstraint(["batch_id"], ["redeem_batch.id"]),
        sa.ForeignKeyConstraint(["used_by_org"], ["customer_org.id"]),
        sa.ForeignKeyConstraint(["ledger_txn_id"], ["ledger_txn.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash"),
    )
    op.create_index("ix_redeem_code_batch", "redeem_code", ["batch_id"])
    op.create_table(
        "refund_order",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column("route", sa.String(length=20), nullable=False),
        sa.Column("payment_order_id", sa.Uuid(), nullable=True),
        sa.Column("bank_account", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("requested_by", sa.String(length=200), nullable=False),
        sa.Column("freeze_txn_id", sa.Uuid(), nullable=False),
        sa.Column("settle_txn_id", sa.Uuid(), nullable=True),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("provider_refund_no", sa.String(length=128), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        _created_at(),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount_micros > 0 AND amount_micros % 10000 = 0", name="refund_order_amount_valid"
        ),
        sa.CheckConstraint(
            "route IN ('original', 'bank_transfer')", name="refund_order_route_valid"
        ),
        sa.CheckConstraint(
            "(route = 'original') = (payment_order_id IS NOT NULL)",
            name="refund_order_original_has_order",
        ),
        sa.CheckConstraint(
            "status IN ('requested', 'approved', 'refunded', 'rejected')",
            name="refund_order_status_valid",
        ),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.ForeignKeyConstraint(["payment_order_id"], ["payment_order.id"]),
        sa.ForeignKeyConstraint(["freeze_txn_id"], ["ledger_txn.id"]),
        sa.ForeignKeyConstraint(["settle_txn_id"], ["ledger_txn.id"]),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_refund_order_status", "refund_order", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_refund_order_status", table_name="refund_order")
    op.drop_table("refund_order")
    op.drop_index("ix_redeem_code_batch", table_name="redeem_code")
    op.drop_table("redeem_code")
    op.drop_table("redeem_batch")
    op.drop_index("ix_payment_order_org_created", table_name="payment_order")
    op.drop_index("ix_payment_order_status_created", table_name="payment_order")
    op.drop_table("payment_order")
    _scope(_ORG_CODES_OLD)  # 有 org_refunding 科目行时会失败：先人工清理
