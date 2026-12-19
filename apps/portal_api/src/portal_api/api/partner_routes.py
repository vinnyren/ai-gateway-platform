"""业务合作。授权范围沿用当前组织与令牌，分成按实际计费出具备查，邀请只在试点赠点。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from gw_contracts import point_store
from gw_domain.plans import BILLING_TZ, TokenLimits
from gw_domain.point_wallet import WalletError
from portal_api import audit, customer, plans
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.point_routes import _enabled
from portal_api.models import ApiToken, CustomerOrgStatus, TokenStatus
from portal_api.price_book import latest

router = APIRouter(prefix="/api/v1/partners")


class Agreement(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    token: uuid.UUID
    name: str = Field(min_length=2, max_length=100)
    purpose: str = Field(min_length=2, max_length=300)
    cap: int = Field(ge=1, le=10**13, strict=True)
    bps: int = Field(ge=0, le=10000, strict=True)


class PartnerLine(Agreement):
    id: uuid.UUID
    stage: str
    org_name: str
    alias: str
    live_cap: int | None
    calls: int
    billed: int
    share: int
    start_at: datetime | None
    end_at: datetime | None


class Review(BaseModel, extra="forbid"):
    decision: Literal["approve", "reject", "end"]
    note: str = Field(min_length=1, max_length=200, pattern=r"\S")


class TokenOption(BaseModel):
    id: uuid.UUID
    alias: str
    ceiling: int | None


class Referral(BaseModel):
    id: uuid.UUID
    units: int
    days: int
    expires_at: datetime
    claimed_at: datetime | None


class PartnerReport(BaseModel):
    apps: list[PartnerLine]
    options: list[TokenOption]
    invitation: Referral | None = None
    redeemed: bool = False
    trial: bool


async def owner(
    request: Request, session: SessionDep, principal: PrincipalDep, org_id: uuid.UUID
) -> None:
    roles = await require_org(request, session, principal, org_id, "ledger", "read")
    if "org_admin" not in roles:
        raise HTTPException(403, "仅组织管理员可操作")
    org = await customer.load_org(session, org_id)
    if org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(409, "请先核对组织状态")


def window(offset: int) -> tuple[datetime, datetime]:
    now = datetime.now(BILLING_TZ)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    for _ in range(offset):
        start = (start - timedelta(days=1)).replace(day=1)
    return start, (start + timedelta(days=32)).replace(day=1)


@router.get("")
async def report(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    org_id: uuid.UUID | None = None,
    previous: bool = False,
) -> PartnerReport:
    options = []
    invite = None
    claimed = False
    if org_id:
        await owner(request, session, principal, org_id)
        now = datetime.now(UTC)
        options = [
            TokenOption(id=t.id, alias=t.alias, ceiling=t.limit_monthly_micros)
            for t in await session.scalars(
                select(ApiToken)
                .where(ApiToken.customer_org_id == org_id, ApiToken.status == TokenStatus.ACTIVE)
                .order_by(ApiToken.alias)
            )
            if not t.expires_at or t.expires_at > now
        ]
        if _enabled(request):
            invite = (
                (
                    await session.execute(
                        text("SELECT * FROM partner_invite WHERE issuer=:org"), {"org": org_id}
                    )
                )
                .mappings()
                .first()
            )
            claimed = bool(
                await session.scalar(
                    text("SELECT 1 FROM partner_invite WHERE recipient=:org"), {"org": org_id}
                )
            )
    else:
        await require(request, session, principal, None, "payment", "read")
    since, until = window(int(previous))
    rows = (
        await session.execute(
            text("""
        SELECT a.*,o.name org_name,t.alias,t.limit_monthly_micros live_cap,r.calls,r.billed,
          floor(r.billed::numeric*a.bps/10000) AS share
        FROM partner_app a JOIN api_token t ON a.token=t.id AND a.org=t.customer_org_id
        JOIN customer_org o ON a.org=o.id
        CROSS JOIN LATERAL (
          SELECT count(*) calls,coalesce(sum(u.bill_micros),0) billed FROM usage_record u
          WHERE u.customer_org_id=a.org AND u.token_id=a.token::text
            AND u.occurred_at>=a.start_at AND u.occurred_at>=:since
            AND u.occurred_at<:until AND (a.end_at IS NULL OR u.occurred_at<a.end_at)
            AND NOT u.unpriced
        ) r WHERE CAST(:org AS uuid) IS NULL OR a.org=:org
        ORDER BY a.created_at DESC
    """),
            {"org": org_id, "since": since, "until": until},
        )
    ).mappings()
    return PartnerReport(
        apps=[
            PartnerLine.model_validate({k: r[k] for k in PartnerLine.model_fields}) for r in rows
        ],
        options=options,
        invitation=Referral.model_validate(invite) if invite else None,
        redeemed=claimed,
        trial=_enabled(request),
    )


async def check_token(session: SessionDep, org: uuid.UUID, body: Agreement) -> ApiToken:
    token = await session.get(ApiToken, body.token, with_for_update=True)
    if (
        not token
        or token.status != TokenStatus.ACTIVE
        or token.customer_org_id != org
        or (token.expires_at and token.expires_at <= datetime.now(UTC))
    ):
        raise HTTPException(409, "请选择组织内有效令牌")
    if token.limit_monthly_micros is not None and body.cap > token.limit_monthly_micros:
        raise HTTPException(409, "申请额度不能高于当前令牌月限额")
    return token


@router.post("/{org_id}/apply")
async def apply(
    org_id: uuid.UUID,
    body: Agreement,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> dict[str, uuid.UUID]:
    await owner(request, session, principal, org_id)
    await check_token(session, org_id, body)
    key = uuid.uuid4()
    try:
        await session.execute(
            text("""
            INSERT INTO partner_app(id,org,token,name,purpose,cap,bps,maker,stage)
            VALUES (:id,:org,:token,:name,:purpose,:cap,:bps,:maker,'pending')
        """),
            dict(id=key, org=org_id, maker=actor.subject, **body.model_dump()),
        )
    except IntegrityError as exc:
        raise HTTPException(409, "此令牌已经关联合作申请") from exc
    await audit.append(
        session, actor, "partner.request", "partner", str(key), after=body.model_dump(mode="json")
    )
    await session.commit()
    return {"id": key}


@router.post("/{app_id}/review")
async def review(
    app_id: uuid.UUID,
    body: Review,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> dict[str, str]:
    await require(request, session, principal, None, "payment", "credit_request")
    row = (
        (
            await session.execute(
                text("SELECT * FROM partner_app WHERE id=:key FOR UPDATE"), {"key": app_id}
            )
        )
        .mappings()
        .first()
    )
    if not row or row["stage"] != ("active" if body.decision == "end" else "pending"):
        raise HTTPException(409, "申请状态已变化")
    if actor.subject == row["maker"]:
        raise HTTPException(403, "申请人不得自审")
    stage = {"approve": "active", "reject": "rejected", "end": "ended"}[body.decision]
    if stage == "active":
        org = await customer.load_org(session, row["org"], share=True)
        if org.status != CustomerOrgStatus.ACTIVE:
            raise HTTPException(409, "组织不可用")
        spec = Agreement.model_validate({k: row[k] for k in Agreement.model_fields})
        token = await check_token(session, row["org"], spec)
        await plans.set_token_limits(
            session,
            actor,
            row["org"],
            token.id,
            TokenLimits(
                daily=token.limit_daily_micros, monthly=spec.cap, total=token.limit_total_micros
            ),
            body.note,
        )
    await session.execute(
        text("""
        UPDATE partner_app SET stage=:stage,
           start_at=CASE WHEN :stage='active' THEN now() ELSE start_at END,
           end_at=CASE WHEN :stage='ended' THEN now() ELSE NULL END WHERE id=:id
    """),
        {"stage": stage, "id": app_id},
    )
    await audit.append(
        session,
        actor,
        "partner." + stage,
        "partner",
        str(app_id),
        after={"stage": stage},
        note=body.note,
    )
    await session.commit()
    return {"stage": stage}


class InviteRequest(BaseModel, extra="forbid"):
    sponsor: uuid.UUID
    points: int = Field(ge=1, le=1000, strict=True)
    days: int = Field(ge=1, le=90, strict=True)


@router.post("/invites")
async def create_invite(
    body: InviteRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Referral:
    await require(request, session, principal, None, "ledger", "adjust_request")
    if not _enabled(request):
        raise HTTPException(403, "仅试运行开放邀请奖励")
    org = await customer.load_org(session, body.sponsor)
    book = await latest(session)
    if not book or org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(409, "请核对组织与价目版本")
    await session.execute(text("SELECT pg_advisory_xact_lock(7932,1)"))
    if await session.scalar(text("SELECT 1 FROM partner_invite WHERE recipient=:o"), {"o": org.id}):
        raise HTTPException(409, "参与过受邀活动的组织不能再次发起邀请")
    item = Referral(
        id=uuid.uuid4(),
        units=body.points * 100,
        days=body.days,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        claimed_at=None,
    )
    result = await session.execute(
        text("""
        INSERT INTO partner_invite(id,issuer,created_at,expires_at,units,days,version)
        VALUES(:id,:org,now(),:expires_at,:units,:days,:version)
        ON CONFLICT(issuer) DO UPDATE SET id=EXCLUDED.id,
          created_at=now(),expires_at=EXCLUDED.expires_at,
          units=EXCLUDED.units,days=EXCLUDED.days,version=EXCLUDED.version
        WHERE partner_invite.claimed_at IS NULL AND
          (partner_invite.expires_at<=now() OR partner_invite.version<>EXCLUDED.version)
        RETURNING id
    """),
        dict(org=org.id, version=book.version, **item.model_dump()),
    )
    if not result.first():
        raise HTTPException(409, "本组织已有有效邀请或奖励记录")
    await audit.append(
        session,
        actor,
        "partner.invitation",
        "customer_org",
        str(org.id),
        after=body.model_dump(mode="json"),
    )
    await session.commit()
    return item


@router.post("/{org_id}/invites/{code}")
async def redeem(
    org_id: uuid.UUID,
    code: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> dict[str, int]:
    if not _enabled(request):
        raise HTTPException(403, "仅试运行开放邀请奖励")
    await owner(request, session, principal, org_id)
    await session.execute(text("SELECT pg_advisory_xact_lock(7932,1)"))
    row = (
        await session.execute(
            text("""
        SELECT i.* FROM partner_invite i JOIN customer_org o ON o.id=i.issuer
        WHERE i.id=:code AND i.issuer<>:org AND i.recipient IS NULL AND i.expires_at>now()
          AND o.status='active' AND NOT EXISTS(
            SELECT 1 FROM partner_invite WHERE issuer=:org OR recipient=:org)
        FOR UPDATE OF i
    """),
            {"code": code, "org": org_id},
        )
    ).first()
    if not row:
        raise HTTPException(409, "邀请码无效、已过期或组织已参加")
    try:
        for org in sorted((org_id, row.issuer)):
            await point_store.order(
                session,
                org,
                f"invite:{code}",
                point_store.Order(kind="gift", version=row.version, units=row.units, days=row.days),
                datetime.now(UTC),
            )
    except WalletError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.execute(
        text("UPDATE partner_invite SET recipient=:org,claimed_at=now() WHERE id=:code"),
        {"org": org_id, "code": code},
    )
    await audit.append(
        session,
        actor,
        "partner.redeem",
        "customer_org",
        str(org_id),
        after={"units": row.units, "days": row.days},
    )
    await session.commit()
    return {"units": row.units}


class ChannelProfit(BaseModel):
    channel: str
    model: str
    mode: str
    calls: int
    unpriced: int
    billed: int
    missing: int
    known_cost: int
    margin: int | None


class BusinessSummary(BaseModel):
    since: datetime
    until: datetime
    active: int
    previous: int
    retained: int
    channels: list[ChannelProfit]


@router.get("/business")
async def business(
    request: Request, session: SessionDep, principal: PrincipalDep, previous: bool = False
) -> BusinessSummary:
    await require(request, session, principal, None, "payment", "read")
    await require(request, session, principal, None, "ledger", "read")
    since, end = window(int(previous))
    prior, _ = window(int(previous) + 1)
    until = min(datetime.now(UTC), end)
    params = {"since": since, "until": until, "prior": prior}
    active, cohort, retained = (
        await session.execute(
            text("""
       WITH customers AS (
         SELECT customer_org_id, bool_or(occurred_at>=:since) active,
                bool_or(occurred_at<:since) past
         FROM usage_record WHERE occurred_at>=:prior AND occurred_at<:until
         GROUP BY customer_org_id
       )
       SELECT count(*) FILTER(WHERE active), count(*) FILTER(WHERE past),
              count(*) FILTER(WHERE active AND past) FROM customers
    """),
            params,
        )
    ).one()
    rows = (
        await session.execute(
            text("""
       WITH usage AS (
         SELECT channel_id channel,model,
         CASE WHEN plan_bucket_id IS NOT NULL THEN '套餐'
              WHEN point_quote->>'wallet'='true' THEN '试点点数' ELSE '按量' END AS mode,
         bill_micros,cost_micros,unpriced FROM usage_record
         WHERE occurred_at>=:since AND occurred_at<:until
       )
       SELECT channel,model,mode,count(*) calls,count(*) FILTER(WHERE unpriced) unpriced,
          sum(bill_micros) billed,count(*) FILTER(WHERE cost_micros IS NULL) missing,
          coalesce(sum(cost_micros),0) known_cost,
          CASE WHEN mode='按量' AND count(cost_micros)=count(*) AND NOT bool_or(unpriced)
               THEN sum(bill_micros)-sum(cost_micros) END AS margin
       FROM usage GROUP BY channel,model,mode ORDER BY billed DESC,channel,model,mode
    """),
            params,
        )
    ).mappings()
    return BusinessSummary(
        since=since,
        until=until,
        active=active,
        previous=cohort,
        retained=retained,
        channels=[ChannelProfit.model_validate(r) for r in rows],
    )
