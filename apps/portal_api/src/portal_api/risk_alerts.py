"""按组织锁扫描余额、预算和单钥风险。只依据结算事实与网关地区样本。"""

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import digest, valkey
from gw_domain.ledger import Balances
from gw_domain.plans import BILLING_TZ
from portal_api import notifications, sms
from portal_api.models import CustomerOrg
from portal_api.settings import Settings

logger = logging.getLogger(__name__)


class RiskRule(BaseModel, extra="forbid"):
    warning: int = Field(70, gt=0, lt=100)
    urgent: int = Field(85, gt=0, lt=100)
    critical: int = Field(95, gt=0, lt=100)
    wallet_micros: int | None = Field(None, gt=0, le=10_000_000_000_000)
    burst: int = Field(1000, ge=1, le=10000000)
    days: int = Field(7, ge=1, le=90)
    media: list[Literal["邮件", "短信", "Webhook"]] = Field(default_factory=list, max_length=3)
    external_media: list[Literal["邮件", "短信", "Webhook"]] = Field(
        default=["邮件", "短信"], max_length=3
    )
    revision: int = Field(0, ge=0)

    @model_validator(mode="after")
    def check_levels(self) -> Self:
        if not self.warning < self.urgent < self.critical:
            raise ValueError("阈值必须从小到大排列")
        if any(len(set(items)) != len(items) for items in (self.media, self.external_media)):
            raise ValueError("渠道重复")
        return self


async def rule(session: AsyncSession, org: UUID) -> RiskRule:
    row = (
        (
            await session.execute(
                text("""
        SELECT warning,urgent,critical,wallet_micros,burst,days,media,external_media,revision
        FROM risk_rule WHERE org=:org"""),
                {"org": org},
            )
        )
        .mappings()
        .first()
    )
    return RiskRule.model_validate(row or {})


class RiskSample(BaseModel):
    subject: str
    label: str
    token_id: UUID | None = None
    cycle: str
    stage: int
    detail: str
    level: str
    webhook: bool = False


def graded(
    rule: RiskRule,
    subject: str,
    label: str,
    used: int,
    limit: int,
    cycle: str,
    token_id: UUID | None = None,
    webhook: bool = False,
) -> RiskSample:
    stages = (rule.warning, rule.urgent, rule.critical, 100)
    stage = sum(used * 100 >= limit * n for n in stages)
    percent = max(0, used * 100 // limit)
    return RiskSample(
        subject=subject,
        label=label,
        token_id=token_id,
        cycle=cycle,
        stage=stage,
        detail=f"已用 {percent}%（¥{sms.yuan(used)} / ¥{sms.yuan(limit)}）",
        level=("正常", "P3", "P2", "P1", "P1")[stage],
        webhook=webhook,
    )


async def _regions(settings: Settings, ids: list[UUID], now: datetime) -> dict[UUID, int] | None:
    if not ids:
        return {}
    try:
        async with (
            asyncio.timeout(1),
            valkey.connect(settings.gateway_valkey_url or settings.valkey_url) as cache,
            cache.pipeline(transaction=False) as pipe,
        ):
            for key in ids:
                pipe.zcount(f"gw:region:{key}", now.timestamp() - 3600, now.timestamp())
            return dict(zip(ids, await pipe.execute(), strict=True))
    except (RedisError, TimeoutError, OSError):
        logger.warning("无法读取令牌地区样本，本次不变更异地告警状态")
        return None


# 令牌限额与网关使用相同的北京时间 spend_day，累计金额包含已归档消费。
_TOKENS = text("""
    SELECT t.id,t.alias,t.expires_at,t.limit_daily_micros,t.limit_monthly_micros,
        t.limit_total_micros,t.pruned_spend_micros,
        coalesce(sum(u.bill_micros) FILTER (WHERE u.spend_day=:today),0) AS daily,
        coalesce(sum(u.bill_micros) FILTER (WHERE u.spend_day>=:month),0) AS monthly,
        coalesce(sum(u.bill_micros),0) AS cumulative,
        count(u.id) FILTER (WHERE u.occurred_at>=:recent) AS calls
    FROM api_token t LEFT JOIN usage_record u
         ON u.customer_org_id=t.customer_org_id AND u.token_id=t.id::text
         AND u.occurred_at<=:now
    WHERE t.customer_org_id=:org AND t.status='ACTIVE'
    GROUP BY t.id ORDER BY t.id
""")

_BUDGETS = text("""
    WITH current AS (
        SELECT DISTINCT ON(subject_id) * FROM customer_budget_version
        WHERE customer_org_id=:org AND effective_at<=:now
        ORDER BY subject_id,version DESC
    )
    SELECT b.subject_id,b.period,b.cap_micros,b.tag,b.reset_at,b.webhook,
      m.display_name,g.name AS team_name,
      coalesce((SELECT sum(CASE WHEN u.point_quote->>'wallet'='true'
            THEN (u.point_quote->>'sale_micros')::bigint ELSE u.bill_micros END)
        FROM usage_record u
        LEFT JOIN api_token t ON u.token_id=t.id::text AND t.customer_org_id=:org
        WHERE u.customer_org_id=:org AND coalesce(u.budget_at,u.occurred_at)<=:now
          AND coalesce(u.budget_at,u.occurred_at)>=greatest(b.reset_at,
             CASE WHEN b.period='monthly' THEN CAST(:m AS timestamptz)
                  ELSE CAST(:d AS timestamptz) END)
          AND (CASE WHEN b.is_team THEN u.budget_team_id=b.subject_id
                  WHEN b.tag IS NOT NULL THEN b.tag=ANY(u.billing_tags)
                  ELSE b.subject_id=:org OR t.member_id=b.subject_id END)
      ),0) AS used
    FROM current b LEFT JOIN member m ON m.customer_org_id=:org AND m.id=b.subject_id
    LEFT JOIN customer_team g ON b.is_team AND g.customer_org_id=:org AND g.id=b.subject_id
    WHERE b.cap_micros IS NOT NULL AND (NOT b.is_team OR g.id IS NOT NULL)
""")


async def samples(
    session: AsyncSession,
    org: CustomerOrg,
    current: Balances,
    settings: Settings,
    now: datetime,
    config: RiskRule,
) -> list[RiskSample]:
    day = datetime.combine(now.astimezone(BILLING_TZ).date(), time(), BILLING_TZ)
    month = day.replace(day=1)
    rows = []
    if org.credit_limit_micros and config.revision:
        rows.append(
            graded(
                config,
                "credit",
                "组织授信",
                current.receivable_micros,
                org.credit_limit_micros,
                "credit",
            )
        )
    elif config.wallet_micros and not org.credit_limit_micros:
        rows.append(
            graded(
                config,
                "wallet",
                "钱包基准额度",
                max(0, config.wallet_micros - current.available(0)),
                config.wallet_micros,
                "wallet",
            )
        )
    for budget in await session.execute(
        _BUDGETS, {"org": org.id, "now": now, "m": month, "d": day}
    ):
        if budget.team_name:
            name = f"团队 {budget.team_name}"
        elif budget.tag:
            name = f"标签 {budget.tag}"
        elif budget.subject_id == org.id:
            name = "组织"
        else:
            name = f"成员 {budget.display_name}"
        period = month if budget.period == "monthly" else day
        start = max(period, budget.reset_at or period)
        rows.append(
            graded(
                config,
                f"budget:{budget.subject_id}",
                name + "预算",
                int(budget.used),
                budget.cap_micros,
                start.isoformat(),
                webhook=budget.webhook,
            )
        )
    keys = (
        await session.execute(
            _TOKENS,
            {
                "org": org.id,
                "now": now,
                "today": day.date(),
                "month": month.date(),
                "recent": now - timedelta(hours=1),
            },
        )
    ).all()
    counts = await _regions(settings, [t.id for t in keys], now)
    for key in keys:
        label = f"令牌 {key.alias}"
        for name, amount, limit, cycle in (
            ("日额度", key.daily, key.limit_daily_micros, day.date().isoformat()),
            ("月额度", key.monthly, key.limit_monthly_micros, month.date().isoformat()),
            ("累计额度", key.cumulative + key.pruned_spend_micros, key.limit_total_micros, "total"),
        ):
            if limit:
                rows.append(
                    graded(
                        config,
                        f"{key.id}:{name}",
                        f"{label} · {name}",
                        int(amount),
                        limit,
                        cycle,
                        key.id,
                    )
                )
        burst = key.calls >= config.burst
        rows.append(
            RiskSample(
                subject=f"{key.id}:burst",
                label=label + " · 调用突增",
                stage=int(burst),
                level="P1" if burst else "正常",
                token_id=key.id,
                cycle="burst",
                detail=f"近 1 小时 {key.calls} 次，提醒阈值 {config.burst} 次",
            )
        )
        count = counts.get(key.id) if counts else None
        changed = bool(count and count > 1)
        rows.append(
            RiskSample(
                subject=f"{key.id}:region",
                label=label + " · 异地调用",
                stage=int(changed),
                level=("P1" if changed else "正常") if count else "未上报",
                token_id=key.id,
                cycle="region",
                detail=f"近 1 小时来自 {count} 个地区"
                if count
                else "地区样本不足，检查网关地区映射与上报",
            )
        )
        if key.expires_at:
            due = key.expires_at <= now + timedelta(days=config.days)
            expired = key.expires_at <= now
            rows.append(
                RiskSample(
                    subject=f"{key.id}:expiry",
                    label=label + " · 有效期",
                    stage=2 if expired else int(due),
                    level="P1" if expired else "P2" if due else "正常",
                    token_id=key.id,
                    cycle=key.expires_at.isoformat(),
                    detail=f"北京时间 {key.expires_at.astimezone(BILLING_TZ):%Y-%m-%d %H:%M} 到期",
                )
            )
    return rows


async def scan_locked(
    session: AsyncSession, org: CustomerOrg, current: Balances, settings: Settings, now: datetime
) -> int:
    config = await rule(session, org.id)
    rows = await samples(session, org, current, settings, now, config)
    previous = {
        r.subject: r
        for r in await session.execute(
            text("SELECT * FROM risk_state WHERE org=:org"), {"org": org.id}
        )
    }
    sent = 0
    # 暂无上报时保持旧水位。过期、撤销的配置则清理，避免再次启用后漏报。
    active = {row.subject for row in rows}
    removed = list(previous.keys() - active)
    if removed:
        await session.execute(
            text("""
            DELETE FROM risk_state WHERE org=:org AND subject=ANY(CAST(:removed AS text[]))
        """),
            {"org": org.id, "removed": removed},
        )
    for row in rows:
        if row.level == "未上报":
            continue
        last = previous.get(row.subject)
        prior = last.stage if last and last.cycle == row.cycle else 0
        if row.stage == prior and (not last or last.cycle == row.cycle):
            continue
        await session.execute(
            text("""
            INSERT INTO risk_state(org,subject,stage,cycle,checked_at)
            VALUES(:org,:subject,:stage,:cycle,:now)
            ON CONFLICT(org,subject) DO UPDATE SET stage=excluded.stage,cycle=excluded.cycle,
                checked_at=excluded.checked_at
        """),
            {
                "org": org.id,
                "subject": row.subject,
                "stage": row.stage,
                "cycle": row.cycle,
                "now": now,
            },
        )
        if row.stage <= prior and row.stage:
            continue
        level = row.level if row.stage else "P3"
        label = row.label if row.stage else row.label + " · 已恢复"
        hint = "请核对调用明细与令牌权限。" if row.token_id else "请核对额度与账单。"
        event = await notifications.notify(
            session,
            org,
            "usage_risk",
            {"subject": label, "level": level, "detail": row.detail + "。" + hint},
            by_email="邮件" in config.external_media,
            by_sms="短信" in config.external_media,
        )
        await session.execute(
            text("""
            INSERT INTO risk_event(notification_id,level,subject,token_id,observed_at)
            VALUES(:notice,:level,:subject,:key,:at)
        """),
            {
                "notice": event.id,
                "level": level,
                "subject": row.subject,
                "key": row.token_id,
                "at": now,
            },
        )
        if "Webhook" in config.external_media:
            hook = digest.RiskEvent(
                id=event.id,
                org=org.id,
                level=level,
                recovered=not row.stage,
                observed_at=now,
                expires=now + timedelta(days=7),
            )
            await session.execute(
                text("INSERT INTO risk_callback(id,hook) VALUES(:id,CAST(:hook AS jsonb))"),
                {"id": event.id, "hook": hook.model_dump_json()},
            )
        if row.webhook:
            await session.execute(
                text("""
                INSERT INTO local_notification_receipt(notification_id,medium)
                VALUES(:notice,'Webhook') ON CONFLICT DO NOTHING
            """),
                {"notice": event.id},
            )
        sent += 1
    return sent
