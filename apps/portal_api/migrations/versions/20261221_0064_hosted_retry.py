"""Allow read-only rechecks for monitored, attested inference processes."""

from alembic import op

revision = "0064"
down_revision = "0063"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE maintenance_retry
          DROP CONSTRAINT maintenance_retry_allowlist,
          ADD CONSTRAINT maintenance_retry_allowlist
            CHECK (task IN ('reconcile-ledger','reconcile-payments','hosted-health'))
    """)


def downgrade() -> None:
    # Preserve earlier retry evidence while rejecting new requests for this task.
    op.execute("""
        ALTER TABLE maintenance_retry
          DROP CONSTRAINT maintenance_retry_allowlist,
          ADD CONSTRAINT maintenance_retry_allowlist
            CHECK (task IN ('reconcile-ledger','reconcile-payments')) NOT VALID
    """)
