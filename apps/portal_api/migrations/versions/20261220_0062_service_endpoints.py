"""Reviewable service addresses. Credentials never belong in this registry."""

from alembic import op

revision = "0062"
down_revision = "0061"


def upgrade() -> None:
    op.execute("""
    CREATE TABLE service_endpoint (
      id uuid PRIMARY KEY,
      kind text NOT NULL CHECK (kind IN (
        'trial','supplier','probe','mcp','guard','pass','agent','subscription')),
      name text NOT NULL,
      channel_id uuid REFERENCES channel(id),
      url text NOT NULL,
      state text NOT NULL CHECK (state IN ('pending','active','rejected','revoked')),
      applicant text NOT NULL,
      note text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      reviewer text, reviewed_at timestamptz, decision_note text,
      CHECK ((kind IN ('trial','supplier','probe')) = (channel_id IS NOT NULL)),
      CHECK (state != 'active' OR (reviewer IS NOT NULL AND applicant<>reviewer))
    )
    """)
    op.execute("""CREATE UNIQUE INDEX endpoint_open ON service_endpoint(kind,name)
                WHERE state IN ('pending','active')""")
    op.execute("""CREATE INDEX endpoint_binding ON service_endpoint(channel_id,kind,state)""")


def downgrade() -> None:
    op.execute("DROP TABLE service_endpoint")
