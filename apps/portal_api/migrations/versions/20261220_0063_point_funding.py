"""Separate balance-backed subscriptions from sandbox orders."""

from alembic import op

revision = "0063"
down_revision = "0062"


def upgrade() -> None:
    op.execute("ALTER TABLE point_offer ADD COLUMN funded boolean NOT NULL DEFAULT false")
    op.execute("""
        CREATE TABLE point_payment (
          org uuid NOT NULL, key text NOT NULL, PRIMARY KEY(org,key),
          ledger_txn_id uuid NOT NULL UNIQUE REFERENCES ledger_txn(id),
          FOREIGN KEY(org,key) REFERENCES point_funds(org,key)
        )
    """)

    op.execute("ALTER TABLE point_refill ADD COLUMN funded boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM point_offer WHERE funded)
            OR EXISTS (SELECT 1 FROM point_payment) THEN
            RAISE EXCEPTION 'balance-backed offer history must be retained';
          END IF;
        END $$
    """)
    op.execute("ALTER TABLE point_refill DROP COLUMN funded")
    op.execute("DROP TABLE point_payment")
    op.execute("ALTER TABLE point_offer DROP COLUMN funded")
