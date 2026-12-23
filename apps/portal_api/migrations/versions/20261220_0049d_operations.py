"""按自然月留存运营成本版本，用于内部经营分析。"""

from alembic import op

revision = "0049d"
down_revision = "0049c"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE operating_expense(
            period text NOT NULL,revision int NOT NULL CHECK(revision>0),
            amount_micros bigint NOT NULL CHECK(amount_micros>=0),
            basis text NOT NULL CHECK(basis IN ('calls','revenue')),
            note text NOT NULL,actor text NOT NULL,at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(period,revision)
        )
    """)
    op.execute("""
        CREATE TRIGGER operating_expense_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
        ON operating_expense FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM operating_expense) THEN
            RAISE EXCEPTION 'archive operating expense versions before downgrade';
        END IF;
    END $$""")
    op.drop_table("operating_expense")
