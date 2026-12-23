"""内控账单明细按提交版本保留。回执独立于客户账本。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0029"
down_revision = "0028"


def upgrade() -> None:
    op.create_table(
        "governance_invoice_line",
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("supplier", sa.String(100), primary_key=True),
        sa.Column("contract_version", sa.String(80), primary_key=True),
        sa.Column("currency", sa.String(3), primary_key=True),
        sa.Column("line_no", sa.String(80), primary_key=True),
        sa.Column(
            "submission_id", sa.BigInteger(), sa.ForeignKey("audit_log.id"), primary_key=True
        ),
        sa.Column("detail", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "governance_receipt",
        sa.Column("receipt_id", sa.String(100), primary_key=True),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("event_id", sa.BigInteger(), sa.ForeignKey("audit_log.id"), nullable=False),
        sa.Column("reverses", sa.String(100), sa.ForeignKey("governance_receipt.receipt_id")),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.CheckConstraint(
            "(reverses IS NULL AND amount_micros > 0) OR "
            "(reverses IS NOT NULL AND amount_micros < 0)",
            name="governance_receipt_sign",
        ),
    )
    for name, condition in [("post", "IS NULL"), ("reverse", "IS NOT NULL")]:
        op.create_index(
            f"governance_receipt_{name}",
            "governance_receipt",
            ["month"],
            unique=True,
            postgresql_where=sa.text(f"reverses {condition}"),
        )
    for table in ("governance_invoice_line", "governance_receipt"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()"
        )


def downgrade() -> None:
    op.drop_table("governance_receipt")
    op.drop_table("governance_invoice_line")
