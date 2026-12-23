"""仅沙箱渠道使用的模拟支付与退款回执，独立于支付单与总账。"""

from alembic import op

revision = "0049e"
down_revision = "0049d"


def upgrade() -> None:
    op.execute("""
      CREATE TABLE sandbox_receipt(
         trade text NOT NULL, provider text NOT NULL,
         amount_micros bigint NOT NULL CHECK(amount_micros>0),
         refund text NOT NULL DEFAULT '',
         delayed boolean NOT NULL DEFAULT false,
         captured_at timestamptz NOT NULL DEFAULT now(),
         PRIMARY KEY(trade,refund)
      )
    """)
    op.execute("CREATE INDEX sandbox_window ON sandbox_receipt(captured_at)")
    op.execute("""
        CREATE TRIGGER sandbox_receipt_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
        ON sandbox_receipt FOR EACH STATEMENT EXECUTE FUNCTION ledger_immutable()
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM sandbox_receipt) THEN
            RAISE EXCEPTION 'archive sandbox receipts before downgrade';
        END IF;
    END $$""")
    op.drop_table("sandbox_receipt")
