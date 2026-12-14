"""credit, monthly statements, overdue suspension

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-14 00:00:00

授信与后付费（方案 5.9、7.4）：客户组织的付款期限与逾期停用前的授信额度、月结账单、
账单核销记录、平台级可调参数（逾期宽限天数）。交易类型新增 statement_settle。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE ledger_txn_kind ADD VALUE IF NOT EXISTS 'statement_settle'")
    op.add_column(
        "customer_org",
        sa.Column("payment_terms_days", sa.Integer(), server_default="15", nullable=False),
    )
    op.add_column(
        "customer_org", sa.Column("suspended_credit_limit_micros", sa.BigInteger(), nullable=True)
    )
    op.create_check_constraint(
        "payment_terms_valid", "customer_org", "payment_terms_days BETWEEN 0 AND 180"
    )
    op.create_table(
        "platform_setting",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("value", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.String(length=255), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("name"),
    )
    op.create_table(
        "monthly_statement",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("charges_micros", sa.BigInteger(), nullable=False),
        sa.Column("cumulative_micros", sa.BigInteger(), nullable=False),
        sa.Column("total_micros", sa.BigInteger(), nullable=False),
        sa.Column("amount_due_micros", sa.BigInteger(), nullable=False),
        sa.Column("paid_micros", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("issue_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("waived_until", sa.Date(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount_due_micros >= 0 AND amount_due_micros % 10000 = 0",
            name="monthly_statement_due_valid",
        ),
        sa.CheckConstraint(
            "paid_micros >= 0 AND paid_micros <= amount_due_micros",
            name="monthly_statement_paid_bounded",
        ),
        sa.CheckConstraint(
            "status IN ('issued', 'settled')", name="monthly_statement_status_valid"
        ),
        sa.CheckConstraint(
            "(status = 'settled') = (paid_micros = amount_due_micros)",
            name="monthly_statement_settled_when_paid",
        ),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("customer_org_id", "period", name="monthly_statement_org_period"),
    )
    op.create_index("ix_monthly_statement_status_due", "monthly_statement", ["status", "due_date"])
    op.create_table(
        "statement_payment",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column("bank_reference", sa.String(length=128), nullable=False),
        sa.Column("ledger_txn_id", sa.Uuid(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount_micros > 0 AND amount_micros % 10000 = 0",
            name="statement_payment_amount_valid",
        ),
        sa.ForeignKeyConstraint(["statement_id"], ["monthly_statement.id"]),
        sa.ForeignKeyConstraint(["ledger_txn_id"], ["ledger_txn.id"]),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("bank_reference"),
        sa.UniqueConstraint("ledger_txn_id"),
    )
    op.create_index("ix_statement_payment_statement", "statement_payment", ["statement_id"])


def downgrade() -> None:
    op.drop_index("ix_statement_payment_statement", table_name="statement_payment")
    op.drop_table("statement_payment")
    op.drop_index("ix_monthly_statement_status_due", table_name="monthly_statement")
    op.drop_table("monthly_statement")
    op.drop_table("platform_setting")
    op.drop_constraint("payment_terms_valid", "customer_org", type_="check")
    op.drop_column("customer_org", "suspended_credit_limit_micros")
    op.drop_column("customer_org", "payment_terms_days")
    # ledger_txn_kind 的枚举值无法删除，保留 statement_settle
