"""maintenance_run: last result of each scheduled task

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-17 09:00:00

定时任务（门户维护任务与 portal_worker archive-usage）每次结束时写入最近一次运行结果，
portal_api 读出来作为 Prometheus 指标（方案 11.1；gw_contracts.job_runs）。每个任务一行。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "maintenance_run",
        sa.Column("task", sa.Text(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        # 对账类任务：差异条数与差额（微元）；其他任务为空
        sa.Column("differences", sa.Integer(), nullable=True),
        sa.Column("difference_micros", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("maintenance_run")
