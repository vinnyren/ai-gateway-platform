"""每个业务来源只保存一个窗口。"""

from alembic import op

revision = "0054"
down_revision = "0053"


def upgrade() -> None:
    op.execute("""CREATE TABLE behavior_count(
        code varchar(24) PRIMARY KEY,window_id bigint NOT NULL,hits bigint NOT NULL)""")


def downgrade() -> None:
    op.execute("DROP TABLE behavior_count")
