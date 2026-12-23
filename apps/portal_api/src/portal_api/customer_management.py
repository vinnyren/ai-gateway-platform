"""客户工作台的目录、账单与审计视图。金额单位始终为整数微元。"""

import csv
import io
from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.customer_management import Isolation
from gw_contracts.downstream import IDENTIFIER_PATTERN, CustomerDelivery
from portal_api.models import CustomerBudgetVersion, CustomerOrg, Member, MemberRole, MemberStatus

Alias = Annotated[str, Field(max_length=100, pattern=IDENTIFIER_PATTERN)]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Subject = Annotated[str, Field(min_length=1, max_length=255)]
Period = Literal["daily", "monthly"]


class ManagementNote(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    note: str = Field(min_length=1, max_length=2000)


class OrganizationEdit(ManagementNote):
    local_traces_only: bool | None = None
    name: Name
    attribution_alias: Alias
    require_attribution: bool


class OrganizationCreate(OrganizationEdit):
    admin_subject: Subject
    admin_name: Name
    admin_alias: Alias


class FollowUp(ManagementNote):
    tier: Literal["trial", "standard", "strategic", "risk"]
    next_contact: date


class GroupEdit(ManagementNote):
    quality_feed: bool | None = None
    incident_feed: bool | None = None
    name: Name
    code: Alias


class ManagedMemberEdit(ManagementNote):
    display_name: Name
    attribution_alias: Alias
    customer_team_id: UUID | None = None
    role: MemberRole


class ManagedMemberCreate(ManagedMemberEdit):
    idp_subject: Subject


class BudgetEdit(ManagementNote):
    tag: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    operation_id: UUID
    expected_version: int = Field(ge=0)
    period: Period
    cap_micros: int | None = Field(gt=0, le=9_000_000_000_000_000)
    cap_centipoints: int | None = Field(default=None, gt=0, le=9_000_000_000_000_000, strict=True)
    rpm: int | None = Field(gt=0, le=1_000_000_000)
    tpm: int | None = Field(gt=0, le=1_000_000_000)
    webhook: bool
    reset: bool = False


class ProductEdit(ManagementNote):
    expected_version: int = Field(ge=0)
    models: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(max_length=500)


class ProductScope(BaseModel):
    product_models: list[str] | None
    product_version: int


class ProductOption(BaseModel):
    model: str
    name: str
    kind: str


class ProductPack(BaseModel):
    name: str
    models: list[str]


class ManagedOrganization(ProductScope):
    content_sample_percent: int
    sample_until: datetime | None
    local_traces_only: bool
    id: UUID
    name: str
    status: str
    kyc_status: str
    attribution_alias: str | None
    require_attribution: bool
    litellm_team_id: str | None


class ManagedMember(ProductScope):
    id: UUID
    display_name: str
    attribution_alias: str | None
    customer_team_id: UUID | None
    role: MemberRole
    status: MemberStatus
    keys: int


class ManagedGroup(ProductScope):
    quality_feed: bool
    incident_feed: bool
    id: UUID
    code: str
    name: str


class BudgetRevision(BaseModel):
    is_team: bool = False
    tag: str | None = None
    subject_id: UUID
    version: int
    period: Period
    cap_micros: int | None
    cap_centipoints: int | None
    rpm: int | None
    tpm: int | None
    webhook: bool
    effective_at: datetime
    reset_at: datetime | None


class ManagementAudit(BaseModel):
    actor: str
    action: str
    occurred_at: datetime
    note: str | None


class TeamFeed(BaseModel):
    team_id: UUID
    stream: str
    total: int
    failed: int
    mean_ms: float | None
    last: datetime


class ManagementDetail(BaseModel):
    products: list[ProductOption]
    packs: list[ProductPack]
    follow_up: FollowUp | None = None
    feeds: list[TeamFeed] = []
    org: ManagedOrganization
    members: list[ManagedMember]
    teams: list[ManagedGroup]
    versions: list[BudgetRevision]
    history: list[ManagementAudit]


class ManagementEvents(BaseModel):
    signer_online: bool
    pending: int
    isolation: list[Isolation]
    deliveries: list[CustomerDelivery]


class CustomerUsageLine(BaseModel):
    member_id: UUID | None
    name: str
    model: str
    org_version: int
    member_version: int
    price_version: int | None
    calls: int
    tokens: int
    bill_micros: int
    cost_micros: int | None
    missing_cost: int
    tags: str
    shadow_points: str | None
    points_missing: int
    channel: str
    token: str
    succeeded: bool
    mode: Literal["cash", "points", "plan"]
    budget_micros: int
    tag_version: int | None
    debited_points: str | None
    debited_requests: int | None
    debited_tokens: int | None
    team_id: UUID | None
    team_name: str | None
    team_version: int


class SpendFilter(BaseModel, extra="forbid"):
    team: UUID | None = None
    month: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}$")
    tag: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    token: str | None = Field(default=None, min_length=1, max_length=64)
    member: UUID | None = None
    model: str | None = Field(default=None, min_length=1, max_length=200)
    channel: str | None = Field(default=None, min_length=1, max_length=200)
    mode: Literal["cash", "points", "plan"] | None = None
    succeeded: bool | None = None
    since: date | None = None
    through: date | None = None


async def get_member(session: AsyncSession, org: CustomerOrg, member_id: UUID) -> Member:
    member = await session.get(Member, member_id, with_for_update=True)
    if not member or member.customer_org_id != org.id:
        raise HTTPException(404, "成员不属于本组织")
    return member


async def protect_admin(session: AsyncSession, member: Member) -> None:
    if member.role == MemberRole.ORG_ADMIN and member.status == MemberStatus.ACTIVE:
        another = await session.scalar(
            select(Member.id).where(
                Member.customer_org_id == member.customer_org_id,
                Member.id != member.id,
                Member.role == MemberRole.ORG_ADMIN,
                Member.status == MemberStatus.ACTIVE,
            )
        )
        if not another:
            raise HTTPException(409, "请先指定另一位在职组织管理员")


def revision(row: CustomerBudgetVersion) -> BudgetRevision:
    return BudgetRevision.model_validate(row, from_attributes=True)


# 按原预扣团队和时刻关联三级预算版本。迟到回调、重置以及成员名变更不会移动计费边界。
_USAGE = text("""
    SELECT k.member_id, coalesce(m.display_name, '未匹配成员') AS name, u.model,
        coalesce(o.version, 0) AS org_version, coalesce(b.version, 0) AS member_version,
        u.price_version, count(*) AS calls,
        sum(coalesce((u.usage->>'input_tokens')::bigint, 0)
            + coalesce((u.usage->>'output_tokens')::bigint, 0)) AS tokens,
        sum(u.bill_micros) AS bill_micros, sum(u.cost_micros) AS cost_micros,
        count(*) FILTER (WHERE u.cost_micros IS NULL) AS missing_cost,
        array_to_string(u.billing_tags, ',') AS tags,
        cast(sum(cast(u.point_quote->>'charged' as numeric)) as text) AS shadow_points,
        count(*) FILTER (WHERE u.point_quote IS NULL) AS points_missing,
        u.channel_id AS channel,u.token_id AS token,u.succeeded,pay.mode,
        sum(CASE WHEN pay.mode='points' THEN (u.point_quote->>'sale_micros')::bigint
            ELSE u.bill_micros END) budget_micros,
        tag.version AS tag_version,
        cast(sum(debit.points) AS text) AS debited_points,
        sum(debit.requests) AS debited_requests, sum(debit.tokens) AS debited_tokens,
        u.budget_team_id AS team_id,
        t.name AS team_name, coalesce(tb.version, 0) AS team_version
    FROM usage_record u
    CROSS JOIN LATERAL (
        SELECT CASE WHEN u.plan_bucket_id IS NOT NULL THEN 'plan'
            WHEN u.point_quote->>'wallet'='true' THEN 'points' ELSE 'cash' END AS mode
    ) pay
    LEFT JOIN point_usage_debit debit ON pay.mode='points' AND debit.org=:org
        AND debit.org=u.customer_org_id AND debit.key=u.settle_key
    LEFT JOIN LATERAL (
        SELECT version FROM customer_budget_version
        WHERE customer_org_id=u.customer_org_id AND tag=CAST(:tag AS text)
          AND effective_at <= coalesce(u.budget_at,u.occurred_at)
        ORDER BY version DESC LIMIT 1
    ) tag ON true
    LEFT JOIN api_token k ON k.id::text=u.token_id AND k.customer_org_id=u.customer_org_id
    LEFT JOIN member m ON m.id=k.member_id AND m.customer_org_id=u.customer_org_id
    LEFT JOIN LATERAL (
        SELECT version FROM customer_budget_version
        WHERE customer_org_id=u.customer_org_id AND subject_id=u.customer_org_id
          AND effective_at <= coalesce(u.budget_at, u.occurred_at)
        ORDER BY version DESC LIMIT 1
    ) o ON true
    LEFT JOIN LATERAL (
        SELECT version FROM customer_budget_version
        WHERE customer_org_id=u.customer_org_id AND subject_id=k.member_id
          AND effective_at <= coalesce(u.budget_at, u.occurred_at)
        ORDER BY version DESC LIMIT 1
    ) b ON true
    LEFT JOIN customer_team t ON t.id=u.budget_team_id AND t.customer_org_id=u.customer_org_id
    LEFT JOIN LATERAL (
        SELECT version FROM customer_budget_version
        WHERE customer_org_id=u.customer_org_id AND is_team AND subject_id=u.budget_team_id
          AND effective_at <= coalesce(u.budget_at, u.occurred_at)
        ORDER BY version DESC LIMIT 1
    ) tb ON true
    WHERE u.customer_org_id=:org
      AND (CAST(:team AS uuid) IS NULL OR u.budget_team_id=:team)
      AND (CAST(:model AS text) IS NULL OR u.model=:model)
      AND (CAST(:member AS uuid) IS NULL OR k.member_id=:member)
      AND (CAST(:channel AS text) IS NULL OR u.channel_id=:channel)
      AND (CAST(:token AS text) IS NULL OR u.token_id=:token)
      AND (CAST(:succeeded AS boolean) IS NULL OR u.succeeded=:succeeded)
      AND (CAST(:mode AS text) IS NULL OR pay.mode=:mode)
      AND (CAST(:tag AS text) IS NULL OR CAST(:tag AS text) = ANY(u.billing_tags))
      AND coalesce(u.budget_at, u.occurred_at) >= CAST(:start AS date) AT TIME ZONE 'Asia/Shanghai'
      AND coalesce(u.budget_at, u.occurred_at) < CAST(:stop AS date) AT TIME ZONE 'Asia/Shanghai'
    GROUP BY 1,2,3,4,5,6,12,u.channel_id,u.token_id,u.succeeded,pay.mode,tag.version,
             u.budget_team_id,t.name,tb.version
    ORDER BY 2,1,3,4,5,6,12,u.channel_id,u.token_id,u.succeeded,pay.mode,tag.version,
             u.budget_team_id,t.name,tb.version
""")


async def customer_usage(
    session: AsyncSession, org_id: UUID, filters: SpendFilter
) -> list[CustomerUsageLine]:
    try:
        start = datetime.strptime(filters.month, "%Y-%m").date()
        stop = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    except ValueError as exc:
        raise HTTPException(422, "月份应为 YYYY-MM") from exc
    since = filters.since or start
    through = filters.through or stop - timedelta(days=1)
    if not start <= since <= through < stop:
        raise HTTPException(422, "起止日需在所选月份内，且结束日不早于开始日")
    rows = await session.execute(
        _USAGE,
        {
            "org": org_id,
            "start": since,
            "stop": through + timedelta(days=1),
            **filters.model_dump(),
        },
    )
    return [CustomerUsageLine.model_validate(r) for r in rows.mappings()]


def usage_csv(rows: list[CustomerUsageLine]) -> str:
    data = io.StringIO()
    writer = csv.writer(data)
    writer.writerow(
        [
            "成员编号",
            "成员",
            "模型",
            "组织预算版本",
            "成员预算版本",
            "价目版本",
            "请求",
            "输入及输出 Token",
            "费用（微元）",
            "已知成本（微元）",
            "成本缺失请求",
            "请求时标签",
            "影子计价（点）",
            "缺少点数快照的请求",
            "渠道",
            "令牌编号",
            "调用成功",
            "扣费方式",
            "预算用量（微元）",
            "所选标签预算版本",
            "点账实扣（点）",
            "点账实扣（次）",
            "点账实扣（Token）",
            "预扣团队 ID",
            "团队名称",
            "团队预算版本",
        ]
    )
    for row in rows:
        values = row.model_dump()
        values["mode"] = {"points": "点点", "cash": "现金", "plan": "套餐"}[row.mode]
        values["succeeded"] = "是" if row.succeeded else "否"
        writer.writerow(
            [
                "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "-", "+", "@")) else v
                for v in values.values()
            ]
        )
    return "\ufeff" + data.getvalue()
