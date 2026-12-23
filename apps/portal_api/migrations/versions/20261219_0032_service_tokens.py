"""服务凭证必须归属部门内的项目，由项目持续持有。"""

from alembic import op

revision = "0032"
down_revision = "0031"


def upgrade() -> None:
    op.drop_constraint("api_token_one_owner", "api_token", type_="check")
    op.create_check_constraint(
        "api_token_one_owner",
        "api_token",
        "(department_id IS NOT NULL AND (employee_id IS NOT NULL OR project_id IS NOT NULL)"
        " AND customer_org_id IS NULL AND member_id IS NULL)"
        " OR (department_id IS NULL AND employee_id IS NULL AND project_id IS NULL"
        " AND customer_org_id IS NOT NULL AND member_id IS NOT NULL)",
    )


def downgrade() -> None:
    # 尚有项目令牌时 PG 会拒绝约束，事务回滚，不会静默转移令牌。
    op.drop_constraint("api_token_one_owner", "api_token", type_="check")
    op.create_check_constraint(
        "api_token_one_owner",
        "api_token",
        "(department_id IS NOT NULL AND employee_id IS NOT NULL"
        " AND customer_org_id IS NULL AND member_id IS NULL)"
        " OR (department_id IS NULL AND employee_id IS NULL AND project_id IS NULL"
        " AND customer_org_id IS NOT NULL AND member_id IS NOT NULL)",
    )
