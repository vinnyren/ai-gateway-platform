"""Personal transport uses provider connections, channel deployments and employee tokens."""

from alembic import op

revision = "0061"
down_revision = "0060"


def upgrade() -> None:
    op.execute("ALTER TABLE provider_connection ADD COLUMN personal_owner varchar(255)")
    op.execute(
        "ALTER TABLE channel ADD COLUMN personal_connection_id uuid "
        "REFERENCES provider_connection(id)"
    )
    op.execute(
        "CREATE UNIQUE INDEX channel_personal_model ON channel(model) "
        "WHERE personal_connection_id IS NOT NULL"
    )
    op.execute(
        "CREATE TABLE playground_scope (subject varchar(255) PRIMARY KEY, "
        "token_id uuid NOT NULL UNIQUE REFERENCES api_token(id))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE playground_scope")
    op.execute("DROP INDEX channel_personal_model")
    op.execute("ALTER TABLE channel DROP COLUMN personal_connection_id")
    op.execute("ALTER TABLE provider_connection DROP COLUMN personal_owner")
