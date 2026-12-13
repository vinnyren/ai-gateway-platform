"""audit log search indexes

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13 12:00:00

审计检索按 id 倒序分页，常用过滤条件各建一个以 id 结尾的复合索引。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES = {
    "ix_audit_log_actor_id": ["actor", "id"],
    "ix_audit_log_action_id": ["action", "id"],
    "ix_audit_log_resource_id": ["resource_type", "resource_id", "id"],
    "ix_audit_log_occurred_at": ["occurred_at"],
}


def upgrade() -> None:
    for name, columns in _INDEXES.items():
        op.create_index(name, "audit_log", columns)


def downgrade() -> None:
    for name in _INDEXES:
        op.drop_index(name, table_name="audit_log")
