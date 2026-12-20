"""组织管理员核对用量、阈值、站内已读与各渠道投递结果。"""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from portal_api import audit, customer, ledger, risk_alerts
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require_org
from portal_api.models import CustomerNotification, CustomerOrgStatus
from portal_api.risk_alerts import RiskRule, RiskSample


async def _admin(
    org_id: UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> None:
    await require_org(request, session, principal, org_id, "customer_org", "manage_contact")


router = APIRouter(prefix="/customer-orgs/{org_id}/risk-alerts", dependencies=[Depends(_admin)])


class NoticeReceipt(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    local_media: list[str]
    email: str | None
    sms: str | None
    email_attempts: int | None
    sms_attempts: int | None
    email_retry: datetime | None
    sms_retry: datetime | None
    webhook: str | None
    webhook_attempts: int | None
    http_status: int | None
    readers: int
    audience: int
    token_id: UUID | None
    observed_at: datetime | None


class RiskBoard(BaseModel):
    rule: RiskRule
    samples: list[RiskSample]
    receipts: list[NoticeReceipt]
    active: bool


@router.get("")
async def risk_board(org_id: UUID, request: Request, session: SessionDep) -> RiskBoard:
    org = await customer.load_org(session, org_id)
    config = await risk_alerts.rule(session, org.id)
    current = await ledger.balances(session, org.id)
    samples = await risk_alerts.samples(
        session, org, current, request.app.state.settings, datetime.now(UTC), config
    )
    rows = await session.execute(
        text("""
        SELECT n.id,n.title,n.created_at,e.status AS email,
               CASE WHEN s.status='sent' AND s.config_id='memory' THEN 'simulated'
                    ELSE s.status END AS sms,
               r.token_id,r.observed_at,
               e.attempts AS email_attempts,s.attempts AS sms_attempts,
               CASE WHEN e.status='pending' THEN e.next_attempt_at END AS email_retry,
               CASE WHEN s.status='pending' THEN s.next_attempt_at END AS sms_retry,
               coalesce(c.status,b.status) AS webhook,
               coalesce(c.attempts,b.attempts) AS webhook_attempts,
               coalesce(c.http_status,b.http_status) AS http_status,
               ARRAY(SELECT medium FROM local_notification_receipt l
                     WHERE l.notification_id=n.id ORDER BY medium) AS local_media,
               cnt.readers,cnt.audience
        FROM (SELECT * FROM customer_notification WHERE customer_org_id=:org
              ORDER BY created_at DESC,id DESC LIMIT 50) n
        LEFT JOIN email_message e ON e.notification_id=n.id
        LEFT JOIN sms_message s ON s.notification_id=n.id
        LEFT JOIN risk_event r ON r.notification_id=n.id
        LEFT JOIN risk_callback c ON c.id=n.id
        LEFT JOIN billing_delivery b ON b.id=n.id AND b.org=:org
        CROSS JOIN LATERAL (
            SELECT count(*) AS audience,
                   count(*) FILTER (WHERE notifications_read_at>=n.created_at) AS readers
            FROM member WHERE customer_org_id=:org AND status='active'
        ) cnt ORDER BY n.created_at DESC,n.id DESC
    """),
        {"org": org.id},
    )
    return RiskBoard(
        rule=config,
        samples=samples,
        active=org.status == CustomerOrgStatus.ACTIVE,
        receipts=[NoticeReceipt.model_validate(r) for r in rows.mappings()],
    )


@router.put("")
async def update_risk(
    org_id: UUID, body: RiskRule, session: SessionDep, actor: ActorDep
) -> RiskRule:
    org = await customer.load_org(session, org_id, lock=True)
    old = await risk_alerts.rule(session, org_id)
    if old.revision != body.revision:
        raise HTTPException(409, "风险阈值已经变更，请刷新后重试")
    if org.credit_limit_micros and body.wallet_micros is not None:
        raise HTTPException(422, "授信组织按授信额度计算，请清空钱包基准")
    params = body.model_dump()
    if "external_media" not in body.model_fields_set:
        # 旧客户端只编辑测试收件箱，不得覆盖已关闭的外发偏好。
        params["external_media"] = old.external_media
    await session.execute(
        text("""
        INSERT INTO risk_rule(org,warning,urgent,critical,wallet_micros,burst,days,
                              media,external_media,revision)
        VALUES(:org,:warning,:urgent,:critical,:wallet_micros,:burst,:days,:media,:external_media,1)
        ON CONFLICT(org) DO UPDATE SET warning=excluded.warning,urgent=excluded.urgent,
        critical=excluded.critical,wallet_micros=excluded.wallet_micros,burst=excluded.burst,
        days=excluded.days,media=excluded.media,external_media=excluded.external_media,
        revision=risk_rule.revision+1
    """),
        {"org": org_id, **params},
    )
    new = await risk_alerts.rule(session, org_id)
    await audit.append(
        session,
        actor,
        "risk.configure",
        "customer_org",
        str(org_id),
        before=old.model_dump(),
        after=new.model_dump(),
    )
    await session.commit()
    return new


@router.post("/scan")
async def scan_risk(org_id: UUID, request: Request, session: SessionDep, actor: ActorDep) -> int:
    org = await customer.load_org(session, org_id, lock=True)
    if org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(409, "组织未启用，不能发起风险检查")
    count = await risk_alerts.scan_locked(
        session,
        org,
        await ledger.balances(session, org_id),
        request.app.state.settings,
        datetime.now(UTC),
    )
    await audit.append(
        session, actor, "risk.scan", "customer_org", str(org_id), after={"sent": count}
    )
    await session.commit()
    return count


@router.post("/drill")
async def drill_notice(org_id: UUID, session: SessionDep, actor: ActorDep) -> UUID:
    await customer.load_org(session, org_id, lock=True)
    notice = CustomerNotification(
        customer_org_id=org_id,
        kind="delivery_drill",
        title="消息接收演练",
        body="这是一条本地测试通知。请在分级提醒中核对回执。",
    )
    session.add(notice)
    await session.flush()
    await audit.append(
        session, actor, "risk.drill", "customer_org", str(org_id), after={"notice": notice.id}
    )
    await session.commit()
    return notice.id
