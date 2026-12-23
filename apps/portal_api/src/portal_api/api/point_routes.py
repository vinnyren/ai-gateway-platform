"""点点账本。仅隔离环境的财务人员可以作试运行分录。"""

import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import point_store
from gw_domain.point_wallet import Batch, Entry, WalletError
from gw_domain.points import PointQuote
from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage
from portal_api import audit, customer
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import UsageIn
from portal_api.models import CustomerOrgStatus, PriceBookVersion
from portal_api.price_book import latest

router = APIRouter(prefix="/customer-orgs/{org_id}/point-wallet")


class PointCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: uuid.UUID
    version: int = Field(gt=0, le=2147483647, strict=True)
    kind: Literal[
        "paid",
        "gift",
        "plan",
        "addon",
        "renew",
        "upgrade",
        "downgrade",
        "refund",
        "cancel",
        "trial",
    ]
    units: int = Field(default=0, ge=0, le=10**10, strict=True)
    unit: Literal["points", "requests", "tokens"] = "points"
    price_micros: int = Field(default=0, ge=0, le=10**12, strict=True)
    months: Literal[1, 3, 12] = 1
    days: int = Field(default=30, ge=1, le=3650, strict=True)
    batch: str = Field(default="", max_length=100)
    model: str = Field(default="*", min_length=1, max_length=200)
    name: str = Field(default="", max_length=64)
    usage: UsageIn | None = None
    channel: str = Field(default="", max_length=200)
    succeeded: bool = True


class PointTransaction(BaseModel):
    ledger_txn_id: uuid.UUID | None
    key: str
    kind: str
    at: datetime
    version: int
    rate_id: int
    rate: int
    micros: int | None
    quote: PointQuote | None
    entries: list[Entry]


class PointGatewayPolicy(BaseModel, extra="forbid"):
    revision: int = Field(ge=0)
    enabled: bool
    fallback: Literal["points", "points_cash", "block", "cash"]
    addon_first: bool
    concurrency: int = Field(ge=0, le=100000, strict=True)
    rpm: int = Field(ge=0, le=1000000, strict=True)


class PointPolicyChange(PointGatewayPolicy):
    reason: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class PointGatewayState(PointGatewayPolicy):
    synced: int
    observed_at: datetime | None
    held: int
    reserved: dict[str, int]


class PointWallet(BaseModel):
    rate: int | None
    policy: PointGatewayState | None
    trial_enabled: bool
    current_version: int | None
    batches: list[Batch]
    transactions: list[PointTransaction]
    frozen: bool
    monthly_residue: dict[str, str]


def _enabled(request: Request) -> bool:
    return request.app.state.settings.env in {"dev", "test", "e2e"}


async def _snapshot(session: AsyncSession, org_id: uuid.UUID, request: Request) -> PointWallet:
    await point_store.lock(session, org_id)
    args = {"org": org_id}
    rows = await session.execute(
        text("""
        SELECT p.ledger_txn_id,t.key,t.kind,t.at,t.version,t.rate_id,r.rate,f.micros,t.quote,
            coalesce((SELECT jsonb_agg(jsonb_build_object(
                'batch',e.batch,'units',e.units,'covered',e.covered) ORDER BY e.batch)
                FROM point_entry e WHERE (e.org,e.key)=(t.org,t.key)), '[]'::jsonb) entries
        FROM point_txn t JOIN point_rate r ON t.rate_id=r.id
        LEFT JOIN point_funds f ON (f.org,f.key)=(t.org,t.key)
        LEFT JOIN point_payment p ON (p.org,p.key)=(t.org,t.key)
        WHERE t.org=:org ORDER BY t.seq DESC LIMIT 100
    """),
        args,
    )
    monthly = await session.execute(
        text("""
        SELECT to_char(t.at AT TIME ZONE 'Asia/Shanghai','YYYY-MM') AS month_key,
               sum(residue)::text residue
        FROM point_rounding r JOIN point_txn t USING(org,key) WHERE org=:org
        GROUP BY 1 ORDER BY 1 DESC LIMIT 12
    """),
        args,
    )
    version = await latest(session, org_id)
    policy = (
        await session.execute(text("SELECT * FROM point_policy WHERE org=:org"), args)
    ).first()
    return PointWallet(
        policy=PointGatewayState.model_validate(policy, from_attributes=True) if policy else None,
        trial_enabled=_enabled(request),
        current_version=version.version if version else None,
        rate=await session.scalar(
            text("""
          SELECT rate FROM point_rate WHERE since_version<=:v ORDER BY since_version DESC LIMIT 1
        """),
            {"v": version.version},
        )
        if version
        else None,
        batches=await point_store.batches(session, org_id),
        transactions=[PointTransaction.model_validate(row) for row in rows.mappings()],
        frozen=bool(
            await session.scalar(
                text("SELECT 1 FROM point_check WHERE org=:org AND mismatches>0 LIMIT 1"), args
            )
        ),
        monthly_residue={row.month_key: row.residue for row in monthly},
    )


@router.get("")
async def read_wallet(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> PointWallet:
    await require_org(request, session, principal, org_id, "ledger", "read")
    await customer.load_org(session, org_id)
    return await _snapshot(session, org_id, request)


@router.put("/policy")
async def set_policy(
    org_id: uuid.UUID,
    body: PointPolicyChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> PointWallet:
    await require(request, session, principal, None, "ledger", "adjust_request")
    org = await customer.load_org(session, org_id, share=True)
    if body.enabled and org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(409, "只能为正常组织启用点点预扣")
    await point_store.lock(session, org_id)
    prior = await _snapshot(session, org_id, request)
    if (prior.policy.revision if prior.policy else 0) != body.revision:
        raise HTTPException(409, "策略已变更，请刷新点账")
    if body.enabled and (prior.frozen or not prior.current_version):
        raise HTTPException(409, "请先解除点账冻结并发布价目")
    if (
        body.enabled
        and not _enabled(request)
        and any(b.id.startswith(("sub:", "trial:", "invite:", "refill:")) for b in prior.batches)
    ):
        raise HTTPException(409, "试运行批次不得用于生产调用")
    await session.execute(
        text("""
        INSERT INTO point_policy(org,revision,enabled,fallback,addon_first,concurrency,rpm)
        VALUES(:org,:revision+1,:enabled,:fallback,:addon_first,:concurrency,:rpm)
        ON CONFLICT(org) DO UPDATE SET revision=EXCLUDED.revision,enabled=EXCLUDED.enabled,
            fallback=EXCLUDED.fallback,addon_first=EXCLUDED.addon_first,
            concurrency=EXCLUDED.concurrency,rpm=EXCLUDED.rpm
    """),
        {"org": org_id, **body.model_dump()},
    )
    result = await _snapshot(session, org_id, request)
    await audit.append(
        session,
        actor,
        "points.gateway",
        "customer_org",
        str(org_id),
        before=prior.policy.model_dump(mode="json") if prior.policy else None,
        after=body.model_dump(exclude={"reason"}) | {"revision": body.revision + 1},
        note=body.reason,
    )
    await session.commit()
    return result


@router.post("/orders")
async def point_order(
    org_id: uuid.UUID,
    body: PointCommand,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> PointWallet:
    await require(request, session, principal, None, "ledger", "adjust_request")
    if not _enabled(request):
        raise HTTPException(403, "当前环境未开放点点试运行")
    org = await customer.load_org(session, org_id, share=True)
    if org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(409, "仅正常客户可参与试运行")
    row = await session.get(PriceBookVersion, body.version)
    if row is None:
        raise HTTPException(404, "价目不存在")
    book = PriceBook.parse(row.content)
    if body.batch and body.batch.startswith(("wallet-plan:", "wallet-refill:")):
        raise HTTPException(409, "实付余额批次不支持模拟变更")
    key = f"trial:{body.request_id}"
    await point_store.lock(session, org_id)
    now = datetime.now(UTC)
    try:
        if body.kind == "trial":
            if body.usage is None or sum(body.usage.model_dump().values()) > 10**9:
                raise WalletError("请提供有效计量数据")
            if await session.scalar(
                text("""
                SELECT 1 FROM bundle_manifest WHERE model=:model AND NOT EXISTS (
                    SELECT 1 FROM point_txn WHERE org=:org AND key=:key
                )
                """),
                {"model": body.model, "org": org_id, "key": key},
            ):
                raise WalletError("组合模型需要实际阶段记录，请在模型上架页试算分摊")
            rule = book.sell_rule(body.model, org.price_tier, str(org_id))
            if rule is None or (
                body.channel
                and (
                    body.channel not in book.channels
                    or book.channels[body.channel].model != body.model
                )
            ):
                raise WalletError("缺少匹配的模型、渠道或价格等级")
            usage = Usage(**body.usage.model_dump())
            quote = book.points.convert(
                book.billing.amount(rule, usage, body.succeeded),
                model=body.model,
                channel=body.channel,
                group=org.price_tier,
                at=now,
                tokens=usage.total_tokens,
            )
            current = await latest(session, org_id)
            if (not current or current.version != body.version) and not await session.scalar(
                text("SELECT 1 FROM point_txn WHERE org=:org AND key=:key"),
                {"org": org_id, "key": key},
            ):
                raise WalletError("价目已更新，请重新确认")
            created = await point_store.consume(
                session,
                org_id,
                key,
                body.version,
                quote,
                body.model,
                usage.total_tokens,
                now,
                trial=True,
                usage=body.usage.model_dump(),
                channel=body.channel,
                group=org.price_tier,
                succeeded=body.succeeded,
            )
        else:
            if body.model != "*" and body.model not in book.models:
                raise WalletError("套餐模型未定价")
            order = point_store.Order(
                **body.model_dump(exclude={"request_id", "usage", "channel", "succeeded"})
            )
            created = await point_store.order(session, org_id, key, order, now)
    except WalletError as exc:
        raise HTTPException(409, str(exc)) from exc
    if created:
        await audit.append(
            session,
            actor,
            f"point_trial.{body.kind}",
            "customer_org",
            str(org_id),
            after=body.model_dump(mode="json"),
        )
    result = await _snapshot(session, org_id, request)
    await session.commit()
    return result


@router.post("/reconcile")
async def check_points(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> point_store.PointCheck:
    await require(request, session, principal, None, "ledger", "adjust_request")
    await customer.load_org(session, org_id)
    await point_store.lock(session, org_id)
    now = datetime.now(UTC)
    check = await point_store.reconcile(session, org_id, now, save=True)
    if not check.discrepancies and await point_store.expire(session, org_id, now):
        check = await point_store.reconcile(session, org_id, now, save=True)
    await audit.append(
        session, actor, "point_trial.reconcile", "customer_org", str(org_id), after=asdict(check)
    )
    await session.commit()
    return check


class RefillRule(BaseModel, extra="forbid"):
    funded: bool = Field(default=False, strict=True)
    enabled: bool
    revision: int = Field(ge=0)
    version: int = Field(ge=1)
    threshold: int = Field(gt=0, le=10**8, strict=True)
    amount: int = Field(gt=0, le=10**7, strict=True)
    daily: int = Field(gt=0, le=10**8, strict=True)


class RefillState(RefillRule):
    checked_at: datetime | None
    outcome: str | None


@router.get("/refill")
async def refill_state(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> RefillState | None:
    await require_org(request, session, principal, org_id, "ledger", "read")
    row = (
        await session.execute(text("SELECT * FROM point_refill WHERE org=:org"), {"org": org_id})
    ).first()
    return RefillState.model_validate(row, from_attributes=True) if row else None


@router.put("/refill")
async def refill_config(
    org_id: uuid.UUID,
    body: RefillRule,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RefillState:
    from portal_api import point_refill

    roles = await require_org(request, session, principal, org_id, "plan", "purchase")
    if "org_admin" not in roles or (body.enabled and not body.funded and not _enabled(request)):
        raise HTTPException(403, "需要组织管理员权限及有效的资金来源")
    if body.daily < body.amount:
        raise HTTPException(422, "每日上限不得小于单次补充")
    await point_store.lock(session, org_id)
    current = await latest(session, org_id)
    if not current or (body.enabled and current.version != body.version):
        raise HTTPException(409, "价目已更新，请重新确认")
    prior = await refill_state(org_id, request, session, principal)
    if (prior.revision if prior else 0) != body.revision:
        raise HTTPException(409, "策略已被修改，请刷新")
    await session.execute(
        text("""
        INSERT INTO point_refill(org,revision,version,enabled,threshold,amount,daily,funded)
        VALUES (:org,:revision+1,:version,:enabled,:threshold,:amount,:daily,:funded)
        ON CONFLICT(org) DO UPDATE SET revision=EXCLUDED.revision,version=EXCLUDED.version,
            enabled=EXCLUDED.enabled,threshold=EXCLUDED.threshold,amount=EXCLUDED.amount,
            funded=EXCLUDED.funded,daily=EXCLUDED.daily,outcome=NULL,checked_at=NULL
    """),
        {"org": org_id, **body.model_dump()},
    )
    await point_refill.evaluate(session, org_id, datetime.now(UTC), trial=_enabled(request))
    result = await refill_state(org_id, request, session, principal)
    assert result
    await audit.append(
        session,
        actor,
        "points.refill",
        "customer_org",
        str(org_id),
        before=prior.model_dump(mode="json") if prior else None,
        after=result.model_dump(mode="json"),
    )
    await session.commit()
    return result
