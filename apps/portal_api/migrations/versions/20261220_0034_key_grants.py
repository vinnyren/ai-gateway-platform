"""平台自有的令牌标签和短期增额。"""

from alembic import op

revision = "0034"
down_revision = "0033"


def upgrade() -> None:
    op.execute("ALTER TABLE api_token ADD COLUMN portal_policy JSONB NOT NULL DEFAULT '{}'::jsonb")
    op.execute(
        "CREATE INDEX api_token_expiring_grants ON api_token ((portal_policy->>'until'))"
        " WHERE portal_policy ? 'until'"
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM api_token WHERE portal_policy <> '{}'::jsonb) THEN
      RAISE EXCEPTION 'clear key grants and tags before downgrade';
    END IF;
    END $$""")
    op.execute("ALTER TABLE api_token DROP COLUMN portal_policy")
