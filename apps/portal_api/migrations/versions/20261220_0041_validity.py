"""合规有效期与渠道轮换凭据。"""

from alembic import op

revision = "0041"
down_revision = "0040"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE compliance_signoff ADD COLUMN expires_at timestamptz;
    """)
    op.execute("""ALTER TABLE channel ADD COLUMN secret_expires_at timestamptz,
           ADD COLUMN secret_version integer NOT NULL DEFAULT 0;""")
    op.execute("""UPDATE channel SET secret_version=1 WHERE secret_sealed IS NOT NULL;
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM compliance_signoff WHERE expires_at IS NOT NULL)
             OR EXISTS (SELECT 1 FROM channel WHERE secret_expires_at IS NOT NULL
               OR secret_version>1) THEN
            RAISE EXCEPTION 'active credential policies prevent downgrade';
          END IF;
          ALTER TABLE compliance_signoff DROP COLUMN expires_at;
          ALTER TABLE channel DROP COLUMN secret_version, DROP COLUMN secret_expires_at;
        END $$;
    """)
