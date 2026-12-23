"""渠道预案。健康摘除、回切观察和人工隔离均与运营启停分开，投影读取两者。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import valkey
from gw_domain.pricing import PriceRule, TokenPrices
from portal_api import audit, channels, model_trial, service_endpoints
from portal_api.models import Channel, ChannelStatus
from portal_api.settings import HostedArtifact, match_hosted

logger = logging.getLogger(__name__)
SYSTEM = audit.Actor("system:supply-monitor", "system")
CIRCUIT_CATEGORY = "共享熔断器假恢复"


class GuardRule(BaseModel):
    automatic: bool = False
    verify_hold: bool = False
    fail_limit: int = Field(3, ge=1, le=20)
    pass_limit: int = Field(2, ge=1, le=20)
    notice_days: int = Field(7, ge=1, le=90)
    contract_end: AwareDatetime | None = None


class GuardStatus(GuardRule):
    revision: int = 0
    state: Literal["normal", "open", "observing", "held"] = "normal"
    guard_reason: str | None = None
    successes: int = 0
    failures: int = 0
    last_check: datetime | None = None
    last_result: str | None = None
    observed_since: datetime | None = None
    last_call: int | None = None
    last_probe: int | None = None


async def current(session: AsyncSession, key: UUID) -> GuardStatus:
    row = (
        (
            await session.execute(
                text("SELECT * FROM supply_monitor WHERE channel_id=:key"), {"key": key}
            )
        )
        .mappings()
        .first()
    )
    return GuardStatus.model_validate(row or {})


async def save(session: AsyncSession, key: UUID, state: GuardStatus) -> None:
    state.revision += 1
    await session.execute(
        text("""
        INSERT INTO supply_monitor(channel_id,automatic,verify_hold,fail_limit,pass_limit,
            notice_days,contract_end,revision,state,guard_reason,successes,failures,last_check,
            last_result,observed_since,last_call,last_probe)
        VALUES(:key,:automatic,:verify_hold,:fail_limit,:pass_limit,:notice_days,:contract_end,
            :revision,:state,:guard_reason,:successes,:failures,:last_check,:last_result,
            :observed_since,:last_call,:last_probe)
        ON CONFLICT(channel_id) DO UPDATE SET
            automatic=:automatic,verify_hold=:verify_hold,fail_limit=:fail_limit,
            pass_limit=:pass_limit,notice_days=:notice_days,contract_end=:contract_end,
            revision=:revision,state=:state,guard_reason=:guard_reason,successes=:successes,
            failures=:failures,last_check=:last_check,last_result=:last_result,
            observed_since=:observed_since,last_call=:last_call,last_probe=:last_probe
    """),
        {"key": key, **state.model_dump()},
    )


async def order(
    session: AsyncSession, key: UUID, category: str, severity: str, summary: str, evidence: str
) -> bool:
    order_id = await session.scalar(
        text("""
        INSERT INTO supply_order(channel_id,category,severity,summary,evidence)
        VALUES(:key,:category,:level,:summary,:evidence) ON CONFLICT DO NOTHING RETURNING id
    """),
        {
            "key": key,
            "category": category,
            "level": severity,
            "summary": summary,
            "evidence": evidence,
        },
    )
    if order_id:
        await session.execute(
            text("SELECT dispatch_duty('supply',:event,:level,:summary)"),
            {
                "event": str(order_id),
                "level": severity,
                "summary": f"{category} · 渠道工单 #{order_id}",
            },
        )
        await audit.append(
            session,
            SYSTEM,
            "supply.order",
            "channel",
            str(key),
            after={"order": order_id, "category": category, "evidence": evidence},
        )
    return bool(order_id)


async def expiry(
    session: AsyncSession, channel: Channel, guard: GuardStatus, now: datetime
) -> None:
    for kind, due in (("凭证", channel.secret_expires_at), ("折扣合同", guard.contract_end)):
        if due and due <= now + timedelta(days=guard.notice_days):
            expired = due <= now
            ref = f"{channel.secret_version}:" if kind == "凭证" else ""
            await order(
                session,
                channel.id,
                kind + ("已过期" if expired else "即将到期"),
                "P1" if expired else "P2",
                ("已到期，核对网关摘除结果后更新" if expired else "请提前更新") + kind,
                ref + due.isoformat(),
            )


async def verification(session: AsyncSession, key: UUID, event: int, sandbox: bool) -> bool:
    """正式证据才能触发预案。演练工单单独标注，始终不改变线上状态。"""
    state = await current(session, key)
    gated = await session.scalar(
        text("SELECT gated FROM channel_control WHERE channel_id=:key"), {"key": key}
    )
    isolate = (state.verify_hold or bool(gated)) and not sandbox
    if isolate and gated:
        await session.execute(
            text(
                "UPDATE channel_control SET admitted=NULL,revision=revision+1 WHERE channel_id=:key"
            ),
            {"key": key},
        )
    await order(
        session,
        key,
        "演练抽检" if sandbox else "验真复核",
        "P1" if isolate else "P2",
        "验真未通过，已申请摘除。复核并完成正式复测后可恢复。"
        if isolate
        else "抽检需复核，核对证据和复测记录。",
        f"probe:{event}",
    )
    if isolate:
        state.state = "held"
        state.guard_reason = "验真未通过"
        state.last_probe = event
        state.successes = state.failures = 0
        await save(session, key, state)
    return isolate


def observe(
    state: GuardStatus, now: datetime, probe: bool | None, calls: list[tuple[int, bool]]
) -> str | None:
    """仅计新样本。真实失败优先于同轮探活成功；半开需真实调用确认。"""
    state.last_check = now
    if not state.automatic or state.state == "held":
        return None
    if state.state == "open":
        if probe is None:
            return None
        state.successes = state.successes + 1 if probe else 0
        if state.successes >= state.pass_limit:
            state.state = "observing"
            state.guard_reason = None
            state.observed_since = now
            state.failures = state.successes = 0
            return "连续探活通过，回切观察"
        return None
    for call_id, ok in calls:
        state.last_call = call_id
        state.failures = 0 if ok else state.failures + 1
        if state.failures >= state.fail_limit:
            break
    if probe is False and not calls:
        state.failures += 1
    elif probe is True and not calls and state.state == "normal":
        state.failures = 0
    if state.failures >= state.fail_limit:
        state.successes = 0
        if state.state == "observing" and calls:
            state.state = "held"
            state.guard_reason = "回切后真实调用连续失败"
            return "假恢复，二次摘除并转人工"
        state.state = "open"
        state.guard_reason = "连续失败"
        return "连续失败，自动摘除"
    if state.state == "observing" and calls and not state.failures:
        state.state = "normal"
        state.observed_since = None
        return "真实调用成功，已恢复"
    return None


async def ping(
    session: AsyncSession,
    channel: Channel,
    box: channels.SecretBox | None,
    transport: httpx.MockTransport | None,
    production: bool,
) -> tuple[bool | None, str]:
    if channel.personal_connection_id is not None:
        return None, "个人套餐仅允许本人手动调用"
    if not channel.base_url or not channel.secret_sealed or not box:
        return None, "需配置兼容地址及有效凭证"
    approved = await service_endpoints.bound(session, channel.id, "trial")
    local = match_hosted(
        session.info.get("local_artifacts", ()), channel.base_url, channel.upstream_model
    )
    if (
        not local
        and not approved
        and not production
        and not isinstance(transport, httpx.MockTransport)
    ):
        return None, "未登记可拨测的服务，请核对试跑地址或自托管节点"
    try:
        secret = box.open(channel)
    except channels.ChannelError:
        return None, "凭证无法解封，请检查密钥环"
    if not secret:
        return None, "未设置凭证"
    # 使用固定样本验证当前部署协议，不向客户结算。生产复用试跑地址白名单。
    result = await model_trial.run_trial(
        channel,
        channel.upstream_model,
        secret,
        PriceRule(TokenPrices(0, 0)),
        transport,
        approved=approved,
        local_artifact=local,
    )
    if "未获服务端授权" in result.summary:
        return None, "未授权试跑地址，请在 Gateway 管理中申请复核"
    return result.ok, result.summary


async def check(
    session: AsyncSession,
    channel: Channel,
    state: GuardStatus,
    box: channels.SecretBox | None,
    transport: httpx.MockTransport | None = None,
    *,
    production: bool = False,
    manual: bool = False,
) -> None:
    now = datetime.now(UTC)
    await expiry(session, channel, state, now)
    if not manual and not state.automatic:
        return
    if channel.status != ChannelStatus.ACTIVE:
        if manual:
            raise HTTPException(409, "仅启用中的渠道允许拨测")
        return
    before = state.state
    state.last_check = now
    expired = any(d and d <= now for d in (channel.secret_expires_at, state.contract_end))
    if expired:
        state.last_result = "凭证或合同已过期，停止拨测和投影"
    else:
        ok, status = await ping(session, channel, box, transport, production)
        policy = await channels.health_policy(session)
        since = now - timedelta(minutes=policy.window_minutes)
        if state.observed_since:
            since = max(since, state.observed_since)
        usage = (
            await session.execute(
                text("""
            SELECT id,succeeded FROM usage_record
            WHERE channel_id=:name AND id>:last AND occurred_at>=:since AND occurred_at<=:now
            ORDER BY id DESC LIMIT :n
        """),
                {
                    "name": channel.name,
                    "last": state.last_call or 0,
                    "since": since,
                    "now": now,
                    "n": state.fail_limit,
                },
            )
        ).all()
        calls = [(int(r.id), bool(r.succeeded)) for r in reversed(usage)]
        state.last_result = f"{status}。本次参考 {len(calls)} 条新结算。"
        action = observe(state, now, ok, calls)
        if action:
            state.last_result += action
            if state.state in ("open", "held"):
                await order(
                    session,
                    channel.id,
                    "假恢复" if state.state == "held" else "连续失败",
                    "P1",
                    action,
                    f"check:{state.revision + 1}",
                )
            else:
                await session.execute(
                    text("SELECT dispatch_duty('supply',:key,'P3',:message)"),
                    {"key": f"return:{channel.id}:{state.revision + 1}", "message": action},
                )
    await save(session, channel.id, state)
    if before != state.state:
        await audit.append(
            session,
            SYSTEM,
            "supply.transition",
            "channel",
            str(channel.id),
            before={"state": before},
            after=state.model_dump(),
        )


async def circuits(url: str, names: list[str]) -> dict[str, int]:
    """仅读取网关记录的半开恢复和二次熔断，不申请探测租约。"""
    if not names:
        return {}
    try:
        async with (
            asyncio.timeout(1),
            valkey.connect(url) as cache,
            cache.pipeline(transaction=False) as pipe,
        ):
            for name in names:
                pipe.hmget(f"gw:route:circuit:{name}", ["opened", "recovered", "until", "relapsed"])
            values = await pipe.execute()
    except (RedisError, TimeoutError, OSError):
        logger.warning("未读到共享熔断器，保留本地巡检")
        return {}
    signals = {}
    for name, values_row in zip(names, values, strict=True):
        try:
            opened, recovered, until, relapsed = (int(v or 0) for v in values_row)
        except (ValueError, TypeError):
            continue
        # 熔断冷却结束后可能已转入半开。直到新的成功上报，仍应为其建单。
        if relapsed > 0:
            signals[name] = relapsed
        elif recovered > 0 and 0 <= opened - recovered < 600 and until > 0:
            signals[name] = opened
    return signals


async def circuit_order(session: AsyncSession, key: UUID, opened: int) -> None:
    await order(
        session,
        key,
        CIRCUIT_CATEGORY,
        "P1",
        "恢复后 10 分钟内再次熔断，请核查真实失败请求。",
        f"circuit:{opened}",
    )


async def recheck_hosted(
    sessions: async_sessionmaker[AsyncSession],
    box: channels.SecretBox | None,
    hosted: tuple[HostedArtifact, ...],
) -> int:
    """Read-only retry. Never re-project, rotate credentials or change circuit state."""
    checked = 0
    async with sessions() as session:
        ids = (await session.execute(text("SELECT channel_id FROM supply_monitor"))).scalars().all()
        for uid in ids:
            channel = await session.get(Channel, uid)
            if (
                not channel
                or channel.status != ChannelStatus.ACTIVE
                or channel.personal_connection_id
                or not match_hosted(hosted, channel.base_url, channel.upstream_model)
            ):
                continue
            status = await current(session, uid)
            if (
                not status.automatic
                or (status.contract_end and status.contract_end <= datetime.now(UTC))
                or (channel.secret_expires_at and channel.secret_expires_at <= datetime.now(UTC))
            ):
                continue
            session.info["local_artifacts"] = hosted
            ok, _ = await ping(session, channel, box, None, False)
            if not ok:
                return 1
            checked += 1
    return 0 if checked else 1


async def scheduled(
    sessions: async_sessionmaker[AsyncSession],
    box: channels.SecretBox | None,
    production: bool,
    cache_url: str,
    hosted: tuple[HostedArtifact, ...] = (),
    *,
    local_only: bool = False,
) -> list[UUID]:
    monitored: list[UUID] = []
    async with sessions() as session:
        records = (
            await session.execute(
                text("""
            SELECT c.id,c.name,c.secret_expires_at IS NOT NULL OR g.channel_id IS NOT NULL AS watch
            FROM channel c LEFT JOIN supply_monitor g ON g.channel_id=c.id
        """)
            )
        ).all()
    signals = await circuits(cache_url, [r.name for r in records])
    for record in records:
        if not record.watch and record.name not in signals:
            continue
        async with sessions.begin() as session:
            channel = await session.get(Channel, record.id, with_for_update=True)
            if (
                channel
                and channel.status != ChannelStatus.ARCHIVED
                and not channel.personal_connection_id
            ):
                if local_only and not match_hosted(
                    hosted, channel.base_url, channel.upstream_model
                ):
                    continue
                session.info["local_artifacts"] = hosted
                monitored.append(channel.id)
                if record.name in signals:
                    await circuit_order(session, record.id, signals[record.name])
                if not record.watch:
                    continue
                await check(
                    session, channel, await current(session, record.id), box, production=production
                )
    return monitored
