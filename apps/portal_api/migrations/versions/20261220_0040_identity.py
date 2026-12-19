"""授权月度快照。"""

from alembic import op

revision = "0040"
down_revision = "0038"


def upgrade() -> None:
    op.execute("ALTER TABLE department ADD COLUMN issue_policy jsonb NOT NULL DEFAULT '{}'")
    op.execute("""
        CREATE TABLE access_review(
          month date NOT NULL, internal boolean NOT NULL,
          captured_at timestamptz NOT NULL DEFAULT now(), rows jsonb NOT NULL,
          PRIMARY KEY(month, internal)
        )
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM department WHERE issue_policy <> '{}'::jsonb) THEN
            RAISE EXCEPTION 'active key issue policy prevents downgrade';
          END IF;
          ALTER TABLE department DROP COLUMN issue_policy;
        END $$;
    """)
    op.execute("DROP TABLE access_review")
