"""实付余额订阅与隔离试运行的点点套餐，使用组织点账与同一扣减、退款、到期逻辑。"""

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from gw_contracts import point_store
from gw_domain.point_wallet import WalletError
from gw_domain.price_book import PriceBook
from portal_api import audit, customer, point_funding
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.point_routes import _enabled
from portal_api.models import CustomerOrgStatus
from portal_api.price_book import latest
from portal_api.product_access import covers_package, effective_models

router = APIRouter()


class OfferIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    unit: Literal["requests", "tokens", "points"]
    quantity: int = Field(gt=0, le=10**10, strict=True)
    price_micros: int = Field(gt=0, le=10**12, strict=True)
    months: Literal[1, 3, 12]
    models: list[str] = Field(default_factory=list, max_length=100)
    concurrency: int = Field(default=0, ge=0, le=100000, strict=True)
    rpm: int = Field(default=0, ge=0, le=1000000, strict=True)
    funded: bool = Field(default=False, strict=True)
    addon_first: bool = False
    fallback: Literal["points", "points_cash", "block", "cash"] = "points"
    trial_days: int = Field(ge=0, le=30, strict=True)
    trial_quantity: int = Field(ge=0, le=10**10, strict=True)

    @model_validator(mode="after")
    def valid(self) -> "OfferIn":
        if any(m.startswith("exp/") for m in (self.model, *self.models)):
            raise ValueError("不能将内部实验模型用于商业套餐")
        if self.models and (
            self.models[0] != self.model
            or len(self.models) != len(set(self.models))
            or "*" in self.models
        ):
            raise ValueError("请选取无重复的已定价模型，或单独选择全部模型")
        if self.trial_quantity > self.quantity or bool(self.trial_quantity) != bool(
            self.trial_days
        ):
            raise ValueError("试用天数与试用额度需同时设置，试用额度不可超过正式额度")
        return self


class OfferOut(OfferIn):
    authorized: bool = True
    id: uuid.UUID
    retired: bool


class TrialSubscription(BaseModel):
    key: str
    offer: uuid.UUID
    action: str
    starts: datetime
    expires: datetime
    quantity: int
    remaining: int
    price_micros: int
    credit_micros: int
    cancel_micros: int
    ledger_txn_id: uuid.UUID | None
    funded: bool
    current: bool


class OfferMetrics(BaseModel):
    offer: uuid.UUID
    trials: int
    active: int
    due: int
    queued: int
    renewals: int
    upgrades: int
    cancellations: int
    net_micros: int


class Shelf(BaseModel):
    metrics: list[OfferMetrics] = Field(default_factory=list)
    pending_change: bool = False
    simulation_allowed: bool
    enabled: bool
    version: int | None
    offers: list[OfferOut]
    subscriptions: list[TrialSubscription]
    tried: list[uuid.UUID]


class Subscribe(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: uuid.UUID
    version: int = Field(gt=0)
    offer: uuid.UUID
    action: Literal["trial", "purchase", "renew", "upgrade", "downgrade", "cancel"]
    use_balance: bool = Field(default=False, strict=True)
    previous: str = Field(default="", max_length=100)


@router.get("/point-offers")
async def offers(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    org_id: uuid.UUID | None = None,
) -> Shelf:
    if org_id:
        await require_org(request, session, principal, org_id, "ledger", "read")
    else:
        await require(request, session, principal, None, "payment", "read")
    simulation_allowed = _enabled(request)
    now = datetime.now(UTC)
    subscriptions = []
    tried = []
    if org_id:
        await point_store.lock(session, org_id)
        tried = list(
            await session.scalars(
                text("SELECT offer FROM point_offer_order WHERE org=:org AND action='trial'"),
                {"org": org_id},
            )
        )
        batches = {b.id: b for b in await point_store.batches(session, org_id)}
        rows = await session.execute(
            text("""
            SELECT origin.key,origin.offer,origin.action,paid.ledger_txn_id
            FROM point_offer_order origin LEFT JOIN point_payment paid USING(org,key)
            WHERE origin.org=:org AND origin.action<>'cancel'
            AND NOT EXISTS (
                SELECT 1 FROM point_txn t
                WHERE t.org=origin.org AND t.kind IN ('upgrade','cancel')
                    AND t.body->>'batch'=origin.key)
        """),
            {"org": org_id},
        )
        for key, offer, action, txn in rows:
            lot = batches[key]
            assert lot.expires is not None
            current = lot.active(now)
            subscriptions.append(
                TrialSubscription(
                    key=key,
                    funded=key.startswith("wallet-plan:"),
                    ledger_txn_id=txn,
                    offer=offer,
                    action=action,
                    starts=lot.starts,
                    expires=lot.expires,
                    quantity=lot.quantity,
                    remaining=lot.remaining,
                    price_micros=lot.price_micros,
                    current=current,
                    credit_micros=lot.upgrade_credit(now) if current else 0,
                    cancel_micros=lot.unused_credit if current else 0,
                )
            )
    metrics = []
    blocked = False
    if org_id:
        blocked = bool(
            await session.scalar(
                text("""
            SELECT 1 FROM point_policy WHERE org=:org AND
                (enabled OR revision<>synced OR held>0)
        """),
                {"org": org_id},
            )
        )
    else:
        # 所有已结束的原订阅由后续退订或升级事件标记，不能只凭额度是否用尽推断。
        summary = await session.execute(
            text("""
            WITH orders AS (
               SELECT o.org,o.key,o.offer,o.action,t.body->>'batch' prior,b.starts,b.expires,
                      coalesce(f.micros,0) funds
               FROM point_offer_order o JOIN point_txn t USING(org,key)
               LEFT JOIN point_batch b ON b.org=o.org AND b.id=o.key
               LEFT JOIN point_funds f ON f.org=o.org AND f.key=o.key
            ), flags AS (
               SELECT o.*,
                   (o.starts<=:now AND o.expires>:now AND NOT EXISTS(
                       SELECT 1 FROM orders ended WHERE ended.org=o.org
                         AND ended.prior=o.key AND ended.action IN ('upgrade','cancel')
                   )) current_term,
                   EXISTS(SELECT 1 FROM orders later WHERE later.org=o.org AND later.prior=o.key
                       AND later.action IN ('downgrade','renew')) scheduled
               FROM orders o
            )
            SELECT offer,
               count(*) FILTER(WHERE current_term AND action='trial') trials,
               count(*) FILTER(WHERE current_term AND action<>'trial') active,
               count(*) FILTER(WHERE current_term AND NOT scheduled
                               AND expires<=:now+interval '7 days') due,
               count(*) FILTER(WHERE starts>:now) queued,
               count(*) FILTER(WHERE action='renew') renewals,
               count(*) FILTER(WHERE action='upgrade') upgrades,
               count(*) FILTER(WHERE action='cancel') cancellations,
               sum(funds) net_micros
            FROM flags GROUP BY offer
        """),
            {"now": now},
        )
        metrics = [OfferMetrics.model_validate(r) for r in summary.mappings()]
    current_book = await latest(session, org_id)
    rows = await session.execute(
        text("""
        SELECT id,name,model,models,concurrency,rpm,addon_first,fallback,unit,
               quantity,price_micros,months,trial_days,trial_quantity,retired,funded
        FROM point_offer WHERE funded OR :sandbox ORDER BY retired,created_at DESC
    """),
        {"sandbox": simulation_allowed},
    )
    scope = await effective_models(session, org_id, None) if org_id else None
    return Shelf(
        enabled=True,
        simulation_allowed=simulation_allowed,
        metrics=metrics,
        pending_change=blocked,
        version=current_book.version if current_book else None,
        offers=[
            OfferOut.model_validate(
                dict(r) | {"authorized": covers_package(scope, r.models or [r.model])}
            )
            for r in rows.mappings()
        ],
        subscriptions=subscriptions,
        tried=tried,
    )


def _trial(request: Request) -> None:
    if not _enabled(request):
        raise HTTPException(403, "该环境不开放点点套餐试运行")


@router.post("/point-offers")
async def publish_offer(
    body: OfferIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> uuid.UUID:
    if not body.funded:
        _trial(request)
    await require(request, session, principal, None, "plan", "request")
    book = await latest(session)
    if not book or (
        body.model != "*"
        and not set(body.models or [body.model]) <= PriceBook.parse(book.content).models.keys()
    ):
        raise HTTPException(409, "请选择已定价的模型")
    id_ = uuid.uuid4()
    try:
        await session.execute(
            text("""
            INSERT INTO point_offer(id,name,model,unit,quantity,price_micros,months,
                                    trial_days,trial_quantity,models,concurrency,rpm,addon_first,fallback,funded)
            VALUES(:id,:name,:model,:unit,:quantity,:price_micros,:months,
                   :trial_days,:trial_quantity,:models,:concurrency,:rpm,:addon_first,:fallback,:funded)
        """),
            {"id": id_, **body.model_dump()},
        )
    except IntegrityError as e:
        raise HTTPException(409, "套餐名称已使用") from e
    await audit.append(
        session, actor, "point_offer.publish", "point_offer", str(id_), after=body.model_dump()
    )
    await session.commit()
    return id_


@router.post("/point-offers/{offer_id}/retire")
async def retire_offer(
    offer_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> uuid.UUID:
    await require(request, session, principal, None, "plan", "retire")
    if not await session.scalar(
        text("""
        UPDATE point_offer SET retired=true WHERE id=:id AND NOT retired RETURNING id
    """),
        {"id": offer_id},
    ):
        raise HTTPException(409, "未找到在售套餐")
    await audit.append(session, actor, "point_offer.retire", "point_offer", str(offer_id))
    await session.commit()
    return offer_id


@router.post("/customer-orgs/{org_id}/point-subscriptions")
async def subscribe(
    org_id: uuid.UUID,
    body: Subscribe,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> str:
    if not body.use_balance:
        _trial(request)
    await require_org(request, session, principal, org_id, "plan", "purchase")
    org = await customer.load_org(session, org_id, share=True)
    if org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(409, "当前组织不可订阅")
    await point_store.lock(session, org_id)
    prefix = "wallet-plan:" if body.use_balance else "sub:"
    key = prefix + str(body.request_id)
    alternate = ("sub:" if body.use_balance else "wallet-plan:") + str(body.request_id)
    args = {"org": org_id, "key": key, "offer": body.offer, "action": body.action}
    prior = (
        await session.execute(
            text("""
        SELECT o.key,o.offer,o.action,t.body FROM point_offer_order o
        JOIN point_txn t USING(org,key) WHERE o.org=:org AND o.key IN (:key,:alternate)
    """),
            {**args, "alternate": alternate},
        )
    ).first()
    if prior:
        if prior.key != key or (
            prior.offer,
            prior.action,
            prior.body["batch"],
            prior.body["version"],
        ) != (
            body.offer,
            body.action,
            body.previous,
            body.version,
        ):
            raise HTTPException(409, "订阅请求号冲突")
        return key
    sku = (
        await session.execute(
            text("""
        SELECT * FROM point_offer WHERE id=:offer FOR SHARE
    """),
            args,
        )
    ).first()
    if not sku or (sku.retired and body.action != "cancel"):
        raise HTTPException(409, "套餐已下架")
    if body.action != "cancel" and not covers_package(
        org.product_models, sku.models or [sku.model]
    ):
        raise HTTPException(403, "套餐包含组织未获授权的产品")
    if sku.funded != body.use_balance or (body.previous and not body.previous.startswith(prefix)):
        raise HTTPException(409, "套餐结算方式不匹配，请重新确认")
    current = await latest(session, org_id)
    if not current or current.version != body.version:
        raise HTTPException(409, "价目已更新，请刷新")
    if (
        body.action != "cancel"
        and sku.model != "*"
        and not set(sku.models or [sku.model]) <= PriceBook.parse(current.content).models.keys()
    ):
        raise HTTPException(409, "模型已停止定价")
    if body.action in ("purchase", "trial") and await session.scalar(
        text("""
        SELECT 1 FROM point_offer_order o JOIN point_batch b ON b.org=o.org AND b.id=o.key
        WHERE o.org=:org AND b.starts<=now() AND b.expires>now()
        AND NOT EXISTS (
            SELECT 1 FROM point_txn t WHERE t.org=o.org AND t.kind IN ('upgrade','cancel')
            AND t.body->>'batch'=o.key)
    """),
        args,
    ):
        raise HTTPException(409, "当前订阅尚未到期，请使用加量包或安排下周期续订")
    trial = body.action == "trial"
    if trial and (
        not sku.trial_days
        or await session.scalar(
            text("""
            SELECT 1 FROM point_offer_order WHERE org=:org AND offer=:offer AND action='trial'
    """),
            args,
        )
    ):
        raise HTTPException(409, "没有剩余试用资格")
    if body.action not in ("purchase", "trial"):
        origin = await session.scalar(
            text("""
            SELECT offer FROM point_offer_order WHERE org=:org AND key=:old AND action<>'cancel'
        """),
            {**args, "old": body.previous},
        )
        if origin is None or (body.action in ("cancel", "renew") and origin != body.offer):
            raise HTTPException(409, "原订阅与套餐不匹配")
    elif body.previous:
        raise HTTPException(422, "新订阅请勿提供原批次")
    order = point_store.Order(
        kind="plan" if body.action in ("purchase", "trial") else body.action,
        version=body.version,
        units=sku.trial_quantity if trial else sku.quantity,
        price_micros=0 if trial else sku.price_micros,
        unit=sku.unit,
        name=sku.name,
        model=sku.model,
        models=sku.models or None,
        batch=body.previous,
        months=sku.months,
        trial_days=sku.trial_days if trial else 0,
    )
    try:
        if not await point_store.order(session, org_id, key, order, datetime.now(UTC)):
            raise HTTPException(409, "订阅请求号已使用")
    except WalletError as exc:
        raise HTTPException(409, str(exc)) from exc
    txn = (
        await point_funding.settle(session, org_id, key, actor.subject)
        if body.use_balance
        else None
    )
    await session.execute(
        text("""
        INSERT INTO point_offer_order(org,key,offer,action)
        VALUES(:org,:key,:offer,:action)
    """),
        args,
    )
    await audit.append(
        session,
        actor,
        "point_offer." + body.action,
        "customer_org",
        str(org_id),
        after={**body.model_dump(mode="json"), "ledger_txn_id": str(txn) if txn else None},
    )
    await session.commit()
    return key
