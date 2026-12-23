"""组织是支付主体，团队和个人只能缩小可直接调用的产品范围。"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.customer_management import intersect_products
from portal_api.models import CustomerOrg, CustomerTeam, Member, MemberStatus


async def effective_models(
    session: AsyncSession, org_id: UUID, member_id: UUID | None
) -> list[str] | None:
    if member_id is None:
        return await session.scalar(
            select(CustomerOrg.product_models).where(CustomerOrg.id == org_id)
        )
    row = (
        await session.execute(
            select(CustomerOrg.product_models, CustomerTeam.product_models, Member.product_models)
            .select_from(Member)
            .join(CustomerOrg, CustomerOrg.id == Member.customer_org_id)
            .outerjoin(
                CustomerTeam,
                (CustomerTeam.id == Member.customer_team_id)
                & (CustomerTeam.customer_org_id == org_id),
            )
            .where(
                Member.id == member_id,
                Member.customer_org_id == org_id,
                Member.status == MemberStatus.ACTIVE,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(403, "未找到有效的组织成员")
    return intersect_products(*row)


def covers_package(scope: list[str] | None, models: list[str]) -> bool:
    # 全模型额度桶随组织权限使用，显式列出的产品必须全部已授权。
    return scope is None or (bool(scope) and ("*" in models or set(models) <= set(scope)))
