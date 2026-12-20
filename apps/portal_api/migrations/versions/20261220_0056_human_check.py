"""每个客户和操作只保留最近一道人机核验题，作答即失效。"""

from alembic import op

revision = "0056"
down_revision = "0055"


def upgrade() -> None:
    op.execute("""CREATE TABLE human_check (
        subject_key text PRIMARY KEY, nonce uuid NOT NULL,
        answer smallint NOT NULL, expires_at timestamptz NOT NULL
    )""")
    op.execute("CREATE INDEX human_check_expiry ON human_check(expires_at)")


def downgrade() -> None:
    op.execute("DROP TABLE human_check")

