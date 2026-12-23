"""权限复核只读授权归属，不查密钥材料。每月首次对账留存当时的授权快照。"""

import uuid
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit
from portal_api.models import (
    AccessReview,
    ApiToken,
    CustomerOrg,
    Department,
    Employee,
    Member,
    Project,
    TokenStatus,
)


class GrantReview(BaseModel):
    token_id: uuid.UUID
    alias: str
    subject: str
    subject_id: uuid.UUID
    subject_status: str
    payer: str
    payer_id: uuid.UUID
    payer_status: str
    scope: str
    project: str | None
    models: list[str]
    status: str
    expires_at: datetime | None
    revoked_at: datetime | None
    daily_micros: int | None
    monthly_micros: int | None
    total_micros: int | None


async def grants(
    session: AsyncSession, internal: bool, org_id: uuid.UUID | None = None
) -> list[GrantReview]:
    query = (
        select(
            ApiToken,
            Employee.display_name,
            Employee.status,
            Member.display_name,
            Member.status,
            Department.name,
            Department.status,
            CustomerOrg.name,
            CustomerOrg.status,
            Project.name,
        )
        .select_from(ApiToken)
        .outerjoin(Employee, ApiToken.employee_id == Employee.id)
        .outerjoin(Member, ApiToken.member_id == Member.id)
        .outerjoin(Department, ApiToken.department_id == Department.id)
        .outerjoin(CustomerOrg, ApiToken.customer_org_id == CustomerOrg.id)
        .outerjoin(Project, ApiToken.project_id == Project.id)
        .order_by(ApiToken.created_at.desc(), ApiToken.id)
    )
    if not internal:
        query = query.where(ApiToken.customer_org_id.is_not(None))
    if org_id:
        query = query.where(ApiToken.customer_org_id == org_id)
    result = []
    now = datetime.now(UTC)
    for token, emp, es, member, ms, dept, ds, org, os, project in await session.execute(query):
        holder_id = token.employee_id or token.member_id or token.project_id
        payer_id = token.department_id or token.customer_org_id
        assert holder_id and payer_id  # api_token_one_owner
        expired = (
            token.status == TokenStatus.ACTIVE and token.expires_at and token.expires_at <= now
        )
        result.append(
            GrantReview(
                token_id=token.id,
                alias=token.alias,
                subject=emp or member or "项目服务账号",
                subject_id=holder_id,
                subject_status=es or ms or ds,
                payer=dept or org,
                payer_id=payer_id,
                payer_status=ds or os,
                scope="部门" if dept else "客户组织",
                project=project,
                models=token.models,
                status="expired" if expired else token.status.value,
                expires_at=token.expires_at,
                revoked_at=token.revoked_at,
                daily_micros=token.limit_daily_micros,
                monthly_micros=token.limit_monthly_micros,
                total_micros=token.limit_total_micros,
            )
        )
    return result


async def monthly_review(session: AsyncSession, internal: bool, month: date | None = None) -> None:
    month = month or datetime.now(ZoneInfo("Asia/Shanghai")).date().replace(day=1)
    if await session.get(AccessReview, (month, internal)):
        return
    rows = await grants(session, internal)
    inserted = await session.scalar(
        insert(AccessReview)
        .values(
            month=month,
            internal=internal,
            rows=[r.model_dump(mode="json") for r in rows],
        )
        .on_conflict_do_nothing()
        .returning(AccessReview.month)
    )
    if inserted:
        await audit.append(
            session,
            audit.Actor(subject="system:review", realm="system"),
            "access.snapshot",
            "access_review",
            month.isoformat(),
            after={"internal": internal, "count": len(rows)},
        )
