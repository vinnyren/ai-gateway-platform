"""渠道协议、容量和上游调用参数。"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIMITS = {
    "rpm": "rpm BETWEEN 1 AND 10000000",
    "tpm": "tpm BETWEEN 1 AND 2000000000",
    "timeout_seconds": "timeout_seconds BETWEEN 1 AND 600",
    "max_retries": "max_retries BETWEEN 0 AND 5",
    "context_tokens": "context_tokens BETWEEN 1 AND 10000000",
    "dimensions": "model_kind = 'embedding' AND dimensions BETWEEN 1 AND 65536",
    "max_documents": "model_kind = 'rerank' AND max_documents BETWEEN 1 AND 10000",
}


def upgrade() -> None:
    for provider in ("cohere", "hosted_vllm"):
        op.execute(f"ALTER TYPE channel_provider ADD VALUE IF NOT EXISTS '{provider}'")
    op.add_column(
        "channel",
        sa.Column("model_kind", sa.String(16), server_default="large_chat", nullable=False),
    )
    op.create_check_constraint(
        "channel_model_kind",
        "channel",
        "model_kind IN ('large_chat', 'small_chat', 'embedding', 'rerank')",
    )
    # 旧渠道没有模型类型。只有明确标为向量且不含对话的模型才自动迁移为向量。
    op.execute(
        """UPDATE channel SET model_kind = 'embedding'
        FROM model_listing l WHERE l.model = channel.model
        AND 'embedding' = ANY(l.capabilities) AND NOT ('chat' = ANY(l.capabilities))"""
    )
    for name, constraint in LIMITS.items():
        op.add_column("channel", sa.Column(name, sa.Integer()))
        op.create_check_constraint(
            f"channel_{name}_range", "channel", f"{name} IS NULL OR ({constraint})"
        )


def downgrade() -> None:
    # 若仍有新供应商的渠道，类型转换会拒绝降级并回滚，防止悄悄换掉供应商。
    op.execute("ALTER TYPE channel_provider RENAME TO channel_provider_0028")
    op.execute(
        """CREATE TYPE channel_provider AS ENUM
        ('openai','anthropic','gemini','vertex_ai','bedrock','deepseek','dashscope',
         'volcengine','zai','moonshot','openai_compatible')"""
    )
    op.execute(
        """ALTER TABLE channel ALTER COLUMN provider TYPE channel_provider
        USING provider::text::channel_provider"""
    )
    op.execute("DROP TYPE channel_provider_0028")
    for name in LIMITS:
        op.drop_column("channel", name)
    op.drop_column("channel", "model_kind")
