"""自托管追踪按客户组织退出，独立于计费和内部审计。"""

from alembic import op

revision = "0038"
down_revision = "0037"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE customer_org ADD COLUMN local_traces_only boolean NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM customer_org WHERE local_traces_only) THEN
            RAISE EXCEPTION 'team trace policy prevents downgrade';
          END IF;
          ALTER TABLE customer_org DROP COLUMN local_traces_only;
        END $$;
    """)
