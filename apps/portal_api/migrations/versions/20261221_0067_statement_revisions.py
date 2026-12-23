"""账单争议补偿按原始流水和审批号追加修订。"""

from alembic import op

revision = "0067"
down_revision = "0066"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE statement_revision(
          statement_id uuid NOT NULL REFERENCES monthly_statement(id),
          revision integer NOT NULL CHECK(revision>1),
          txn_id uuid NOT NULL UNIQUE REFERENCES ledger_txn(id),
          approval_id uuid NOT NULL UNIQUE REFERENCES approval(id),
          account text NOT NULL CHECK(account IN ('gifted','paid')),
          delta_micros bigint NOT NULL CHECK(delta_micros<>0),
          memo varchar(500) NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY(statement_id,revision)
        )""")
    op.execute("""
        CREATE FUNCTION keep_statement_revision() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION '账单修订只能追加'; END;
        $$""")
    op.execute("""
        CREATE TRIGGER statement_revision_append_only BEFORE UPDATE OR DELETE
        ON statement_revision FOR EACH ROW EXECUTE FUNCTION keep_statement_revision()
    """)


def downgrade() -> None:
    op.execute("DROP TABLE statement_revision")
    op.execute("DROP FUNCTION keep_statement_revision()")
