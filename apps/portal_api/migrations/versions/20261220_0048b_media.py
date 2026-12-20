"""允许专用的图片生成和音频转写渠道，不改既有渠道类型和价格。"""

from alembic import op

revision = "0048b"
down_revision = "0048"


def upgrade() -> None:
    op.drop_constraint("channel_model_kind", "channel", type_="check")
    op.create_check_constraint(
        "channel_model_kind",
        "channel",
        "model_kind IN ('large_chat','small_chat','embedding','rerank',"
        "'image_generation','transcription')",
    )


def downgrade() -> None:
    # 如仍存在新类型渠道，校验会阻止降级，以免误写为文本渠道。
    op.drop_constraint("channel_model_kind", "channel", type_="check")
    op.create_check_constraint(
        "channel_model_kind",
        "channel",
        "model_kind IN ('large_chat','small_chat','embedding','rerank')",
    )
