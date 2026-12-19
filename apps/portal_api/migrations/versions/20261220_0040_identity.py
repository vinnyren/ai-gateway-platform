"""授权月度快照。"""

from alembic import op

revision = "0040"
down_revision = "0038"


def upgrade() -> None:
    op.execute("ALTER TABLE api_token ADD COLUMN previous_id uuid REFERENCES api_token(id)")
    op.create_index("ix_api_token_previous_id", "api_token", ["previous_id"])
    op.execute("""
        CREATE TABLE portal_session(
          id varchar(64) PRIMARY KEY, realm varchar(24) NOT NULL, subject varchar(255) NOT NULL,
          stable boolean NOT NULL, device varchar(180) NOT NULL, peer varchar(128) NOT NULL,
          first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL,
          expires_at timestamptz NOT NULL, trusted boolean NOT NULL DEFAULT false,
          changed boolean NOT NULL DEFAULT false, revoked boolean NOT NULL DEFAULT false
        )
    """)
    op.create_index("ix_portal_session_user", "portal_session", ["realm", "subject", "expires_at"])
    op.execute("""
        CREATE TABLE recovery_grant(
          id uuid PRIMARY KEY, requester varchar(255) NOT NULL,
          applicant_session varchar(64) NOT NULL REFERENCES portal_session(id),
          checker varchar(255), checker_session varchar(64) REFERENCES portal_session(id),
          reason varchar(300) NOT NULL, expires_at timestamptz NOT NULL,
          revoked boolean NOT NULL DEFAULT false, CHECK(requester <> checker)
        )
    """)
    op.create_index("ix_recovery_grant_expires_at", "recovery_grant", ["expires_at"])
    op.create_index("ix_recovery_grant_applicant_session", "recovery_grant", ["applicant_session"])
    op.execute("ALTER TABLE department ADD COLUMN issue_policy jsonb NOT NULL DEFAULT '{}'")
    op.execute("""
        CREATE TABLE access_review(
          month date NOT NULL, internal boolean NOT NULL,
          captured_at timestamptz NOT NULL DEFAULT now(), rows jsonb NOT NULL,
          PRIMARY KEY(month, internal)
        )
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE api_token DROP COLUMN previous_id")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM portal_session WHERE revoked) THEN
            RAISE EXCEPTION 'session revocations prevent downgrade';
          END IF;
          DROP TABLE recovery_grant;
          DROP TABLE portal_session;
        END $$;
    """)
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM department WHERE issue_policy <> '{}'::jsonb) THEN
            RAISE EXCEPTION 'active key issue policy prevents downgrade';
          END IF;
          ALTER TABLE department DROP COLUMN issue_policy;
        END $$;
    """)
    op.execute("DROP TABLE access_review")
