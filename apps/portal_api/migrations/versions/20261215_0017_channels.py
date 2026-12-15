"""channels: channel registry with compliance level; department experiment access

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-15 02:00:00

渠道由门户维护并投影为 LiteLLM 部署（cleanroom/channels.md）。内部实验渠道只服务 exp/ 模型
（ADR-0018），库里用检查约束再守一道。部门默认不开通内部实验权限。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEVELS = ("official", "domestic_subscription", "internal_experiment")
PROVIDERS = (
    "openai",
    "anthropic",
    "gemini",
    "vertex_ai",
    "bedrock",
    "deepseek",
    "dashscope",
    "volcengine",
    "zai",
    "moonshot",
    "openai_compatible",
)
STATUSES = ("active", "disabled", "archived")


def upgrade() -> None:
    op.add_column(
        "department",
        sa.Column("experiment_access", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "channel",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(63), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column(
            "compliance_level",
            postgresql.ENUM(*LEVELS, name="compliance_level"),
            nullable=False,
        ),
        sa.Column("provider", postgresql.ENUM(*PROVIDERS, name="channel_provider"), nullable=False),
        sa.Column("upstream_model", sa.String(200), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=True),
        sa.Column("secret_kek", sa.String(64), nullable=True),
        sa.Column("secret_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("weight", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("priority", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("status", postgresql.ENUM(*STATUSES, name="channel_status"), nullable=False),
        sa.Column("projected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("projection_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("weight BETWEEN 1 AND 1000", name="channel_weight_range"),
        sa.CheckConstraint("priority BETWEEN 0 AND 100", name="channel_priority_range"),
        sa.CheckConstraint(
            "(secret_kek IS NULL) = (secret_sealed IS NULL)", name="channel_secret_complete"
        ),
        sa.CheckConstraint(
            "(compliance_level = 'internal_experiment') = (model LIKE 'exp/%')",
            name="channel_experiment_prefix",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index("ix_channel_model", "channel", ["model"])


def downgrade() -> None:
    op.drop_index("ix_channel_model", table_name="channel")
    op.drop_table("channel")
    for name in ("channel_status", "channel_provider", "compliance_level"):
        op.execute(f"DROP TYPE {name}")
    op.drop_column("department", "experiment_access")
