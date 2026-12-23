"""第三方应用审批与专用令牌绑定。"""

from alembic import op

revision = "0048"
down_revision = "0047"


def upgrade() -> None:
    op.execute("""
       CREATE TABLE partner_app (
         id uuid PRIMARY KEY,org uuid NOT NULL REFERENCES customer_org(id),
         token uuid NOT NULL REFERENCES api_token(id), name varchar(100) NOT NULL,
         purpose varchar(300) NOT NULL,cap bigint NOT NULL CHECK(cap>0),
         bps int NOT NULL CHECK(bps BETWEEN 0 AND 10000), maker varchar(255) NOT NULL,
         stage text NOT NULL CHECK(stage IN ('pending','active','rejected','ended')),
         start_at timestamptz,end_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
       )
    """)
    op.execute("""CREATE UNIQUE INDEX partner_app_active ON partner_app(token)
            WHERE stage IN ('pending','active')""")
    op.execute("""
       CREATE TABLE partner_invite (
          id uuid PRIMARY KEY,issuer uuid NOT NULL UNIQUE REFERENCES customer_org(id),
          recipient uuid UNIQUE REFERENCES customer_org(id),created_at timestamptz NOT NULL,
          expires_at timestamptz NOT NULL, claimed_at timestamptz,
          units bigint NOT NULL CHECK(units>0),
          days int NOT NULL CHECK(days>0), version integer NOT NULL REFERENCES price_book(version)
       )
    """)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT 1 FROM partner_app) OR EXISTS(SELECT 1 FROM partner_invite) THEN
        RAISE EXCEPTION 'partner agreements or referrals require retention';
      END IF;
      DROP TABLE partner_invite;
      DROP TABLE partner_app;
    END $$""")
