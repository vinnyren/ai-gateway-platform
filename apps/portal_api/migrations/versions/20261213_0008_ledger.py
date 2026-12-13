"""ledger

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13 20:00:00

双分录账本（方案 5.8、ADR-0005）。数据库兜底三条不变式：
- 交易与分录只增不改；
- 每笔交易至少两条分录、合计为零（提交时由延迟约束触发器校验）；
- 科目余额缓存只能由分录插入触发器更新，应用无法直接改写。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TXN_KIND = postgresql.ENUM(
    "top_up", "gift", "consumption", "adjustment", name="ledger_txn_kind", create_type=False
)


def upgrade() -> None:
    TXN_KIND.create(op.get_bind())
    op.create_table(
        "ledger_account",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=True),
        sa.Column("balance_micros", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint(
            "(code IN ('org_paid', 'org_gifted', 'org_receivable'))"
            " = (customer_org_id IS NOT NULL)",
            name="ledger_account_org_scope",
        ),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "code",
            "customer_org_id",
            name="ledger_account_code_org",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_table(
        "ledger_txn",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", TXN_KIND, nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=True),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("actor", sa.String(length=255), nullable=False),
        sa.Column("memo", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["approval_id"], ["approval.id"]),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        op.f("ix_ledger_txn_customer_org_id"), "ledger_txn", ["customer_org_id"], unique=False
    )
    op.create_table(
        "ledger_entry",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("txn_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.BigInteger(), nullable=False),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount_micros <> 0", name="ledger_entry_nonzero"),
        sa.ForeignKeyConstraint(["account_id"], ["ledger_account.id"]),
        sa.ForeignKeyConstraint(["txn_id"], ["ledger_txn.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ledger_entry_account_id"), "ledger_entry", ["account_id"], unique=False
    )
    op.create_index(op.f("ix_ledger_entry_txn_id"), "ledger_entry", ["txn_id"], unique=False)

    # 交易与分录只增不改：错账用新的冲正交易更正
    op.execute(
        """
        CREATE FUNCTION ledger_immutable() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("ledger_txn", "ledger_entry"):
        op.execute(
            f"""
            CREATE TRIGGER {table}_immutable
                BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
                FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
            """
        )
    op.execute(
        """
        CREATE TRIGGER ledger_account_no_delete
            BEFORE DELETE OR TRUNCATE ON ledger_account
            FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
        """
    )

    # 余额缓存：分录插入时累加。科目行上的 UPDATE 同时把并发入账串行化
    op.execute(
        """
        CREATE FUNCTION ledger_entry_apply() RETURNS trigger AS $$
        BEGIN
            UPDATE ledger_account SET balance_micros = balance_micros + NEW.amount_micros
            WHERE id = NEW.account_id;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER ledger_entry_apply
            AFTER INSERT ON ledger_entry
            FOR EACH ROW EXECUTE FUNCTION ledger_entry_apply()
        """
    )
    # 科目只能由上面的触发器改余额（触发器深度 ≥ 2），科目归属不可改
    op.execute(
        """
        CREATE FUNCTION ledger_account_guard() RETURNS trigger AS $$
        BEGIN
            IF pg_trigger_depth() < 2
               OR NEW.id <> OLD.id
               OR NEW.code IS DISTINCT FROM OLD.code
               OR NEW.customer_org_id IS DISTINCT FROM OLD.customer_org_id THEN
                RAISE EXCEPTION 'ledger_account balances change only through ledger entries';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER ledger_account_guard
            BEFORE UPDATE ON ledger_account
            FOR EACH ROW EXECUTE FUNCTION ledger_account_guard()
        """
    )

    # 借贷平衡：提交时校验每笔交易至少两条分录且合计为零（交易行与分录行各挂一个，
    # 没有分录的交易也会被拦下）
    op.execute(
        """
        CREATE FUNCTION ledger_txn_balanced() RETURNS trigger AS $$
        DECLARE
            txn uuid;
            n bigint;
            total numeric;
        BEGIN
            -- 两个分支分开写：PL/pgSQL 只在执行到时才解析 NEW 的字段
            IF TG_TABLE_NAME = 'ledger_txn' THEN
                txn := NEW.id;
            ELSE
                txn := NEW.txn_id;
            END IF;
            SELECT count(*), coalesce(sum(amount_micros), 0) INTO n, total
            FROM ledger_entry WHERE txn_id = txn;
            IF n < 2 OR total <> 0 THEN
                RAISE EXCEPTION 'ledger transaction % is unbalanced (% entries, sum %)',
                    txn, n, total;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("ledger_txn", "ledger_entry"):
        op.execute(
            f"""
            CREATE CONSTRAINT TRIGGER {table}_balanced
                AFTER INSERT ON {table}
                DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW EXECUTE FUNCTION ledger_txn_balanced()
            """
        )


def downgrade() -> None:
    for table in ("ledger_txn", "ledger_entry"):
        op.execute(f"DROP TRIGGER {table}_balanced ON {table}")
        op.execute(f"DROP TRIGGER {table}_immutable ON {table}")
    op.execute("DROP TRIGGER ledger_entry_apply ON ledger_entry")
    op.execute("DROP TRIGGER ledger_account_guard ON ledger_account")
    op.execute("DROP TRIGGER ledger_account_no_delete ON ledger_account")
    op.execute("DROP FUNCTION ledger_txn_balanced()")
    op.execute("DROP FUNCTION ledger_account_guard()")
    op.execute("DROP FUNCTION ledger_entry_apply()")
    op.execute("DROP FUNCTION ledger_immutable()")
    op.drop_index(op.f("ix_ledger_entry_txn_id"), table_name="ledger_entry")
    op.drop_index(op.f("ix_ledger_entry_account_id"), table_name="ledger_entry")
    op.drop_table("ledger_entry")
    op.drop_index(op.f("ix_ledger_txn_customer_org_id"), table_name="ledger_txn")
    op.drop_table("ledger_txn")
    op.drop_table("ledger_account")
    TXN_KIND.drop(op.get_bind())
