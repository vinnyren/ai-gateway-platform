"""customer org, member, onboarding flag; token owner is department or customer org

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ORG_STATUS = ("pending", "active", "frozen", "overdue_suspended", "closed")


def upgrade() -> None:
    op.create_table(
        "customer_org",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("status", sa.Enum(*_ORG_STATUS, name="customer_org_status"), nullable=False),
        sa.Column(
            "billing_mode", sa.Enum("prepaid", "postpaid", name="billing_mode"), nullable=False
        ),
        sa.Column("price_tier", sa.String(length=50), nullable=False),
        sa.Column("credit_limit_micros", sa.BigInteger(), nullable=False),
        sa.Column(
            "kyc_status",
            sa.Enum("none", "pending", "verified", "rejected", name="kyc_status"),
            nullable=False,
        ),
        sa.Column("litellm_team_id", sa.String(length=64), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("credit_limit_micros >= 0", name="credit_limit_non_negative"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("litellm_team_id"),
    )
    op.create_table(
        "member",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_org_id", sa.Uuid(), nullable=False),
        sa.Column("idp_subject", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("role", sa.Enum("org_admin", "org_member", name="member_role"), nullable=False),
        sa.Column("status", sa.Enum("active", "disabled", name="member_status"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["customer_org_id"], ["customer_org.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idp_subject"),
    )
    op.create_index("ix_member_customer_org_id", "member", ["customer_org_id"])
    op.create_table(
        "platform_flag",
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sa.String(length=255), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("name"),
    )

    op.alter_column("api_token", "department_id", nullable=True)
    op.alter_column("api_token", "employee_id", nullable=True)
    op.add_column("api_token", sa.Column("customer_org_id", sa.Uuid(), nullable=True))
    op.add_column("api_token", sa.Column("member_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "api_token_customer_org_id_fkey", "api_token", "customer_org", ["customer_org_id"], ["id"]
    )
    op.create_foreign_key("api_token_member_id_fkey", "api_token", "member", ["member_id"], ["id"])
    op.create_index("ix_api_token_customer_org_id", "api_token", ["customer_org_id"])
    op.create_index("ix_api_token_member_id", "api_token", ["member_id"])
    op.create_check_constraint(
        "api_token_one_owner",
        "api_token",
        "(department_id IS NOT NULL AND employee_id IS NOT NULL"
        " AND customer_org_id IS NULL AND member_id IS NULL)"
        " OR (department_id IS NULL AND employee_id IS NULL AND project_id IS NULL"
        " AND customer_org_id IS NOT NULL AND member_id IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("api_token_one_owner", "api_token", type_="check")
    op.drop_index("ix_api_token_member_id", table_name="api_token")
    op.drop_index("ix_api_token_customer_org_id", table_name="api_token")
    op.drop_constraint("api_token_member_id_fkey", "api_token", type_="foreignkey")
    op.drop_constraint("api_token_customer_org_id_fkey", "api_token", type_="foreignkey")
    op.drop_column("api_token", "member_id")
    op.drop_column("api_token", "customer_org_id")
    op.alter_column("api_token", "employee_id", nullable=False)
    op.alter_column("api_token", "department_id", nullable=False)
    op.drop_table("platform_flag")
    op.drop_index("ix_member_customer_org_id", table_name="member")
    op.drop_table("member")
    op.drop_table("customer_org")
    for enum in (
        "member_status",
        "member_role",
        "kyc_status",
        "billing_mode",
        "customer_org_status",
    ):
        op.execute(f"DROP TYPE {enum}")
