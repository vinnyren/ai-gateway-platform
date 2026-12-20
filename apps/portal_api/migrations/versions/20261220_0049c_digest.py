"""账单摘要、分级预算提醒与投递状态。"""

from alembic import op

revision = "0049c"
down_revision = "0049b"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE billing_digest
            ADD COLUMN by_email boolean NOT NULL DEFAULT false,
            ADD COLUMN by_webhook boolean NOT NULL DEFAULT false,
            ADD COLUMN thresholds integer[] NOT NULL DEFAULT '{70,85,95}'
    """)
    op.execute("""
        CREATE TABLE billing_delivery(
            id uuid PRIMARY KEY REFERENCES customer_notification(id),
            org uuid NOT NULL REFERENCES customer_org(id),
            kind text NOT NULL,
            period text NOT NULL,
            hook jsonb,
            status text CHECK(status IN ('pending','delivered','failed','expired')),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(org,kind,period)
        )
    """)
    op.execute("CREATE INDEX billing_delivery_recent ON billing_delivery(org,created_at DESC)")
    op.execute("""
        CREATE INDEX billing_delivery_due ON billing_delivery(created_at)
          WHERE status='pending'
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM billing_delivery) THEN
            RAISE EXCEPTION 'archive the delivery history before downgrade';
        END IF;
    END $$""")
    op.drop_table("billing_delivery")
    op.execute("""
        ALTER TABLE billing_digest DROP COLUMN by_email,
          DROP COLUMN by_webhook, DROP COLUMN thresholds
    """)
