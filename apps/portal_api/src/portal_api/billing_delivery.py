"""账单与预算提醒，同一账期和阈值只入队一次。网关负责签名与受控地址投递。"""

import uuid
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import digest, valkey
from portal_api.models import CustomerNotification, EmailMessage


async def enqueue(
    session: AsyncSession,
    org: uuid.UUID,
    now: datetime,
    kind: Literal["billing_digest", "budget_threshold"],
    period: str,
    spend: int,
    cap: int | None,
    threshold: int | None,
    by_email: bool,
    by_webhook: bool,
    statement_id: uuid.UUID | None = None,
) -> None:
    identity = uuid.uuid5(uuid.NAMESPACE_URL, f"billing-delivery:{org}:{kind}:{period}")
    if await session.get(CustomerNotification, identity):
        return
    title = "用量账单订阅" if threshold is None else f"组织预算用量已达到 {threshold}%"
    amount = f"¥{spend // 1000000}.{spend % 1000000:06d}"
    body = (
        f"{period}，已结算调用的预算用量为 {amount}。"
        "含按量费用与点点抵扣前的计费金额，按北京时间统计，月结应付额以正式账单为准。"
        if threshold is None
        else f"本期预算已用 {amount}，达到 {threshold}% 提醒线，请前往充值与账单核对预计耗尽日。"
    )
    if statement_id:
        body += f"关联月结账单 {statement_id}，可在充值与账单下载或申请开票。"
    session.add(
        CustomerNotification(id=identity, customer_org_id=org, kind=kind, title=title, body=body)
    )
    await session.flush()
    if by_email:
        session.add(EmailMessage(customer_org_id=org, notification_id=identity, kind=kind))
    payload = digest.DigestEvent(
        id=identity,
        event=kind,
        org=org,
        period=period,
        spend_micros=spend,
        budget_micros=cap,
        threshold=threshold,
        expires=now + timedelta(days=7),
    )
    await session.execute(
        text("""
        INSERT INTO billing_delivery(id,org,kind,period,hook,status,created_at)
        VALUES(:id,:org,:kind,:period,CAST(:hook AS jsonb),:status,:now)
    """),
        {
            "id": identity,
            "org": org,
            "kind": kind,
            "period": period,
            "hook": payload.model_dump_json() if by_webhook else None,
            "status": "pending" if by_webhook else None,
            "now": now,
        },
    )


async def publish(factory: async_sessionmaker[AsyncSession], url: str, now: datetime) -> None:
    """先提交站内信，后尝试外发。离线时下一轮继续处理，不阻塞其他账单。"""
    for table, model, queue in (
        ("billing_delivery", digest.DigestEvent, digest.PENDING),
        ("risk_callback", digest.RiskEvent, digest.RISK_PENDING),
    ):
        async with factory.begin() as session:
            pending = list(
                await session.scalars(
                    text(f"""
                    SELECT hook FROM {table} WHERE status='pending'
                    ORDER BY checked_at NULLS FIRST, created_at LIMIT 500 FOR UPDATE SKIP LOCKED
                """)
                )
            )
            if not pending:
                continue
            async with valkey.connect(url) as client:
                for raw in pending:
                    event = model.model_validate(raw)
                    key = digest.RECEIPT + str(event.id)
                    cached = await client.get(key)
                    if not cached and event.expires > now:
                        await client.zadd(queue, {event.model_dump_json(): 0}, nx=True)
                        # 轮转等待回执的记录，避免前 500 个未确认事件阻塞后续组织。
                        await session.execute(
                            text(f"UPDATE {table} SET checked_at=:at WHERE id=:id"),
                            {"at": now, "id": event.id},
                        )
                        continue
                    result = (
                        digest.DigestResult.model_validate_json(cached)
                        if cached
                        else digest.DigestResult(status="expired")
                    )
                    if result.status != "unconfigured":
                        await session.execute(
                            text(f"""
                            UPDATE {table} SET status=:status,attempts=:attempts,
                                http_status=:http_status,checked_at=:at WHERE id=:id
                        """),
                            {**result.model_dump(), "id": event.id, "at": now},
                        )
