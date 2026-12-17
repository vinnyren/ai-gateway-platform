"""console rbac: staff accounts, custom roles, department tree

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-17 01:00:00

运营与内控后台（ADR-0022）：员工账号（首次登录登记、可停用）、自定义角色（功能点、成员、
数据范围）；部门增加上级，支持「本部门及下属」数据范围。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _created_at() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.add_column(
        "department",
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("department.id"), nullable=True),
    )
    op.create_index("ix_department_parent_id", "department", ["parent_id"])
    op.create_table(
        "staff_account",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("idp_subject", sa.String(255), nullable=False, unique=True),
        sa.Column("username", sa.String(255), nullable=True),
        sa.Column(
            "idp_roles",
            postgresql.ARRAY(sa.String(50)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("disabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
    )
    op.create_table(
        "staff_role",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("code", sa.String(50), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("remark", sa.String(500), nullable=True),
        sa.Column("data_scope", sa.String(20), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _created_at(),
        sa.CheckConstraint(
            "data_scope IN ('all', 'department_tree', 'department')",
            name="data_scope_known",
        ),
    )
    op.create_table(
        "staff_role_permission",
        sa.Column(
            "role_id",
            sa.Uuid(),
            sa.ForeignKey("staff_role.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("permission", sa.String(100), primary_key=True),
    )
    op.create_table(
        "staff_role_member",
        sa.Column(
            "role_id",
            sa.Uuid(),
            sa.ForeignKey("staff_role.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("staff_account.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("granted_by", sa.String(255), nullable=False),
        _created_at(),
    )
    op.create_index("ix_staff_role_member_account_id", "staff_role_member", ["account_id"])


def downgrade() -> None:
    op.drop_table("staff_role_member")
    op.drop_table("staff_role_permission")
    op.drop_table("staff_role")
    op.drop_table("staff_account")
    op.drop_index("ix_department_parent_id", "department")
    op.drop_column("department", "parent_id")
