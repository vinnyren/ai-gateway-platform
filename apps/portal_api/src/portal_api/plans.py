"""套餐（方案 5.7）：套餐定义经审批发布、下架；客户组织购买；令牌限额。

- 发布：运营提交完整的套餐定义（编码、名称、价格、有效天数、额度桶），财务复核后成为不可改的
  套餐行；同一编码同时只能有一张待审单，编码已存在则拒绝（改价请发布新编码、下架旧的）。
- 下架：运营直接下架并入审计；已购的订阅照常有效到期。
- 购买：组织管理员用余额购买（赠送 → 实付 → 授信），同一事务写账本（plan_purchase，营业收入，
  不可退款）与订阅、额度桶；价格为 0 的套餐不入账。余额以 PG 账本为准，不扣除网关上
  尚未结算的预扣，所以并发调用较多时余额可能被结算透支（与流式超额同样处理）。
- 网关侧生效由 portal_worker 的 resync 完成（最多一个周期，默认 15 秒）。
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import ledger_store
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.plans import TokenLimits, parse_bucket, parse_plan
from portal_api import audit
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.customer import load_org
from portal_api.models import (
    ApiToken,
    Approval,
    CustomerOrgStatus,
    EntitlementBucket,
    Plan,
    PlanSubscription,
)
from portal_api.product_access import covers_package


class PlanPublish(BaseModel):
    plan: dict[str, Any]

    @field_validator("plan")
    @classmethod
    def _valid(cls, plan: dict[str, Any]) -> dict[str, Any]:
        parse_plan(plan)  # PlanError 是 ValueError，pydantic 会转成校验错误
        return plan


def plan_state(plan: Plan | None) -> dict[str, Any]:
    if plan is None:
        return {"exists": False}
    return {
        "code": plan.code,
        "name": plan.name,
        "price_micros": plan.price_micros,
        "duration_days": plan.duration_days,
        "buckets": plan.buckets,
        "status": plan.status,
    }


async def by_code(session: AsyncSession, code: str, *, lock: bool = False) -> Plan | None:
    query = select(Plan).where(Plan.code == code)
    if lock:
        query = query.with_for_update()
    plan: Plan | None = await session.scalar(query)
    return plan


async def _snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    plan = await by_code(session, target_id)
    if plan is not None:
        raise ApprovalError(409, "plan code already exists; publish under a new code")
    return plan_state(None)


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, PlanPublish)
    spec = parse_plan(payload.plan)
    if spec.code != approval.target_id:
        raise ApprovalError(422, "plan code does not match the approval target")
    if await by_code(session, spec.code) is not None:
        raise ApprovalError(409, "plan code already exists")
    plan = Plan(
        id=uuid.uuid4(),
        code=spec.code,
        name=spec.name,
        price_micros=spec.price_micros,
        duration_days=spec.duration_days,
        buckets=[b.to_dict() for b in spec.buckets],
        status="active",
        approval_id=approval.id,
    )
    session.add(plan)
    await session.flush()
    return plan_state(None), plan_state(plan)


async def _project(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    """套餐由 portal_worker 同步到 Valkey，这里无需调用网关。"""


PLAN_PUBLISH = register(
    ApprovalKind(
        type="plan_publish",
        target_type="plan",
        payload_model=PlanPublish,
        submit_permission=("plan", "request"),
        decide_permission=("plan", "approve"),
        snapshot=_snapshot,
        apply=_apply,
        project=_project,
        department_of=lambda _target: None,
    )
)


async def retire(session: AsyncSession, actor: audit.Actor, code: str, note: str) -> Plan:
    plan = await by_code(session, code, lock=True)
    if plan is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "plan not found")
    if plan.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "plan is already retired")
    before = plan_state(plan)
    plan.status = "retired"
    plan.retired_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "plan.retire",
        "plan",
        code,
        before=before,
        after=plan_state(plan),
        note=note,
    )
    return plan


def subscription_state(sub: PlanSubscription, plan: Plan) -> dict[str, Any]:
    return {
        "customer_org_id": str(sub.customer_org_id),
        "plan": plan.code,
        "price_micros": sub.price_micros,
        "starts_at": sub.starts_at.isoformat(),
        "expires_at": sub.expires_at.isoformat(),
    }


async def purchase(
    session: AsyncSession,
    actor: audit.Actor,
    org_id: uuid.UUID,
    code: str,
    *,
    purchase_key: str | None = None,
    now: datetime | None = None,
) -> tuple[PlanSubscription, Plan]:
    """购买套餐。调用方提交。余额不足 402，组织未开户 409，套餐不存在或已下架 404。"""
    now = now or datetime.now(UTC)
    org = await load_org(session, org_id, lock=True)
    # 组织锁串行化同号并发请求。已提交的购买即使停售、余额耗尽也可安全重放。
    if purchase_key is not None:
        previous = (
            await session.execute(
                select(PlanSubscription, Plan)
                .join(Plan, Plan.id == PlanSubscription.plan_id)
                .where(
                    PlanSubscription.customer_org_id == org_id,
                    PlanSubscription.purchase_key == purchase_key,
                )
            )
        ).one_or_none()
        if previous is not None:
            if previous.Plan.code != code:
                raise HTTPException(status.HTTP_409_CONFLICT, "purchase key used for another plan")
            return previous.PlanSubscription, previous.Plan
    if org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"customer org is {org.status}")
    plan = await by_code(session, code)
    if plan is None or plan.status != "active":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "plan not found or retired")
    if not all(covers_package(org.product_models, b["models"]) for b in plan.buckets):
        raise HTTPException(403, "套餐包含组织未获授权的产品")
    sub = PlanSubscription(
        id=uuid.uuid4(),
        customer_org_id=org_id,
        plan_id=plan.id,
        purchase_key=purchase_key,
        price_micros=plan.price_micros,
        starts_at=now,
        expires_at=now + timedelta(days=plan.duration_days),
        created_by=actor.subject,
    )
    if plan.price_micros > 0:
        current = await ledger_store.balances(session, org_id, lock=True)
        if current.available(org.credit_limit_micros) < plan.price_micros:
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "insufficient balance")
        posted = await ledger_store.consume(
            session,
            org_id,
            org.credit_limit_micros,
            plan.price_micros,
            idempotency_key=f"plan:{sub.id}",
            actor=actor.subject,
            memo=f"plan {plan.code}",
            kind="plan_purchase",
        )
        sub.ledger_txn_id = posted.txn_id
    session.add(sub)
    await session.flush()
    for position, raw in enumerate(plan.buckets):
        spec = parse_bucket(raw)
        session.add(
            EntitlementBucket(
                id=uuid.uuid4(),
                subscription_id=sub.id,
                customer_org_id=org_id,
                position=position,
                models=list(spec.models),
                unit=spec.unit.value,
                limit_value=spec.limit,
                window=spec.window.value,
            )
        )
    await session.flush()
    await audit.append(
        session,
        actor,
        "plan.purchase",
        "plan_subscription",
        str(sub.id),
        after=subscription_state(sub, plan),
    )
    return sub, plan


def token_limits_state(token: ApiToken) -> dict[str, Any]:
    return {
        "daily_micros": token.limit_daily_micros,
        "monthly_micros": token.limit_monthly_micros,
        "total_micros": token.limit_total_micros,
    }


async def set_token_limits(
    session: AsyncSession,
    actor: audit.Actor,
    org_id: uuid.UUID,
    token_id: uuid.UUID,
    limits: TokenLimits,
    note: str,
) -> ApiToken:
    token = await session.get(ApiToken, token_id, with_for_update=True, populate_existing=True)
    if token is None or token.customer_org_id != org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found in org")
    ceiling = await session.scalar(
        text("SELECT cap FROM partner_app WHERE token=:token AND stage='active'"),
        {"token": token_id},
    )
    if ceiling is not None and (limits.monthly is None or limits.monthly > ceiling):
        raise HTTPException(409, "应用合作期间不可提高至已核准额度以上，请先结束合作")
    before = token_limits_state(token)
    token.limit_daily_micros = limits.daily
    token.limit_monthly_micros = limits.monthly
    token.limit_total_micros = limits.total
    await audit.append(
        session,
        actor,
        "token.set_limits",
        "api_token",
        str(token.id),
        before=before,
        after=token_limits_state(token),
        note=note,
    )
    return token
