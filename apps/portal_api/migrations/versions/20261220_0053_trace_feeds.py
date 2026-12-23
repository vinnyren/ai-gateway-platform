"""团队脱敏观测目的地和幂等送达记录。"""

from alembic import op

revision = "0053"
down_revision = "0052"


def upgrade() -> None:
    op.execute("""ALTER TABLE customer_team ADD COLUMN quality_feed boolean NOT NULL DEFAULT false,
        ADD COLUMN incident_feed boolean NOT NULL DEFAULT false,
        ADD COLUMN routes_since timestamptz DEFAULT now() NOT NULL""")
    op.execute("ALTER TABLE member ADD COLUMN joined_team_at timestamptz NOT NULL DEFAULT now()")
    op.execute("""CREATE TABLE team_trace_feed(
        org_id uuid NOT NULL,team_id uuid NOT NULL,stream varchar(16) NOT NULL,
        fingerprint varchar(64) NOT NULL,at timestamptz NOT NULL,ok boolean NOT NULL,
        stage varchar(48) NOT NULL,duration_ms bigint,
        PRIMARY KEY(org_id,team_id,stream,fingerprint),
        FOREIGN KEY(org_id,team_id)
          REFERENCES customer_team(customer_org_id,id) ON DELETE CASCADE)""")
    op.execute("CREATE INDEX trace_feed_time ON team_trace_feed(at)")


def downgrade() -> None:
    op.execute("DROP TABLE team_trace_feed")
    op.execute("ALTER TABLE member DROP COLUMN joined_team_at")
    op.execute("""ALTER TABLE customer_team DROP COLUMN quality_feed,
        DROP COLUMN incident_feed,DROP COLUMN routes_since""")
