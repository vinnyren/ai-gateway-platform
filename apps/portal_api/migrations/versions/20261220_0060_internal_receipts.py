"""内部模型请求的幂等与脱敏观测回执。渠道、发布、路由和价目沿用平台表。"""

from alembic import op

revision = "0060"
down_revision = "0059"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE internal_call_receipt (
            request_id varchar(32) PRIMARY KEY,
            token_id uuid NOT NULL REFERENCES api_token(id),
            channel_id uuid NOT NULL REFERENCES channel(id),
            price_version integer NOT NULL REFERENCES price_book(version),
            started_at timestamptz NOT NULL,
            evidence jsonb NOT NULL
        )
    """)
    op.execute(
        "CREATE INDEX internal_receipt_time ON internal_call_receipt(token_id, started_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE internal_call_receipt")
