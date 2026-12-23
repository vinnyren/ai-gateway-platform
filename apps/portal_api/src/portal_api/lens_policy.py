"""智能观测只提出收紧建议。采纳与回滚均先复核，策略按模型独立递增。"""

import asyncio
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import valkey
from gw_contracts.lens_guard import GUARDS, LensGuard, LensRules, publish_guard
from gw_contracts.litellm_admin import LiteLLMAdminError
from portal_api.approvals import ApprovalError, ApprovalKind, CacheProjection, register
from portal_api.lens_intelligence import Kind, LensMetric, fingerprint
from portal_api.models import Approval


class LensProposal(BaseModel):
    fingerprint: str
    signal: LensMetric
    hours: int
    until: datetime
    before: LensGuard
    rules: LensRules
    advice: str
    status: str


class LensChange(BaseModel):
    proposal: LensProposal | None
    restore_version: int | None
    rules: LensRules
    summary: str


class LensHistory(BaseModel):
    approval_id: uuid.UUID
    created_at: datetime
    model: str
    status: str
    before: LensGuard
    change: LensChange
    version: int | None
    latest: bool
    deployed: bool | None = None


def suggested(current: LensRules, kind: Kind) -> tuple[LensRules, str]:
    if kind == "cost":
        return current.model_copy(update={"output_tokens": 2048}), (
            "要求显式指定输出上限，每次最多 2,048 Token。核对渠道单位成本及现行售价。"
        )
    if kind == "latency":
        return current.model_copy(update={"input_chars": 8192}), (
            "将文本输入限至 8,192 字符。检查慢渠道并评估延迟优先路由。"
        )
    advice = (
        "暂停该模型的新请求。复核低分样例，重新评测通过后申请回滚。"
        if kind == "quality"
        else "暂停该模型的新请求。排查失败原因并验证备用路由后申请回滚。"
    )
    return current.model_copy(update={"paused": True}), advice


async def proposals(
    session: AsyncSession, rows: list[LensMetric], hours: int, until: datetime
) -> list[LensProposal]:
    """批量读取策略版本、处置结果和在途审批，避免逐条查询。"""
    if not rows:
        return []
    models = {r.model for r in rows}
    guards = {m: LensGuard(model=m, version=0, rules=LensRules()) for m in models}
    for row in (
        await session.execute(
            text("""
        SELECT DISTINCT ON (model) model,version,rules FROM lens_guard
        WHERE model=ANY(:models) ORDER BY model,version DESC
    """),
            {"models": list(models)},
        )
    ).mappings():
        guards[row["model"]] = LensGuard.model_validate(dict(row))
    keys = [fingerprint(r, hours, guards[r.model].version) for r in rows]
    statuses = {
        key: status
        for key, status in await session.execute(
            text("""
        SELECT d.fingerprint,coalesce(a.status::text,'dismissed') FROM lens_decision d
        LEFT JOIN approval a ON a.id=d.approval_id WHERE d.fingerprint=ANY(:keys)
    """),
            {"keys": keys},
        )
    }
    pending = set(
        await session.scalars(
            text("""
        SELECT target_id FROM approval WHERE type='lens_guard' AND target_id=ANY(:models)
        AND status IN ('pending','approved')
    """),
            {"models": list(models)},
        )
    )
    items = []
    for signal, key in zip(rows, keys, strict=True):
        before = guards[signal.model]
        rules, advice = suggested(before.rules, signal.kind)
        status = statuses.get(key)
        if not status and signal.model in pending:
            status = "awaiting"
        elif not status and before.rules == rules:
            status = "covered"
        items.append(
            LensProposal(
                fingerprint=key,
                signal=signal,
                hours=hours,
                until=until,
                before=before,
                rules=rules,
                advice=advice,
                status=status or "open",
            )
        )
    return items


async def awaiting(session: AsyncSession, model: str) -> bool:
    return bool(
        await session.scalar(
            text("""
        SELECT 1 FROM approval WHERE type='lens_guard' AND target_id=:model
        AND status IN ('pending','approved')
    """),
            {"model": model},
        )
    )


async def lock_model(session: AsyncSession, model: str) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:model,7044))"), {"model": model}
    )


async def version_of(session: AsyncSession, model: str, version: int | None = None) -> LensGuard:
    row = (
        (
            await session.execute(
                text("""
        SELECT model,version,rules FROM lens_guard WHERE model=:model
        AND version=coalesce(CAST(:version AS int),version) ORDER BY version DESC LIMIT 1
    """),
                {"model": model, "version": version},
            )
        )
        .mappings()
        .first()
    )
    if row:
        return LensGuard.model_validate(dict(row))
    if version:
        raise ApprovalError(409, "护栏历史版本不存在")
    return LensGuard(model=model, version=0, rules=LensRules())


async def _snapshot(session: AsyncSession, model: str) -> dict[str, Any]:
    return (await version_of(session, model)).model_dump()


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, LensChange)
    model = approval.target_id
    await lock_model(session, model)
    before = await version_of(session, model)
    if before.model_dump() != approval.current or not approval.checker:
        raise ApprovalError(409, "复核目标已变化，请重新提交")
    if payload.proposal:
        p = payload.proposal
        decision = await session.scalar(
            text("""
            SELECT evidence FROM lens_decision
            WHERE fingerprint=:key AND approval_id=:approval
        """),
            {"key": p.fingerprint, "approval": approval.id},
        )
        if decision != p.model_dump(mode="json") or p.before != before or p.signal.model != model:
            raise ApprovalError(409, "建议与原始证据不一致")
        rules, _ = suggested(before.rules, p.signal.kind)
    elif payload.restore_version is not None and 0 <= payload.restore_version < before.version:
        rules = (await version_of(session, model, payload.restore_version)).rules
    else:
        raise ApprovalError(409, "需要已核验的建议或有效的回滚目标")
    if rules != payload.rules or rules == before.rules:
        raise ApprovalError(409, "护栏内容已变化，请重新提交")
    after = LensGuard(model=model, version=before.version + 1, rules=rules)
    await session.execute(
        text("""
        INSERT INTO lens_guard(model,version,rules,approval_id)
        VALUES (:model,:version,CAST(:rules AS jsonb),:approval)
    """),
        {
            "model": model,
            "version": after.version,
            "rules": rules.model_dump_json(),
            "approval": approval.id,
        },
    )
    return before.model_dump(), after.model_dump()


async def _publish(session: AsyncSession, url: str, model: str) -> None:
    guard = await version_of(session, model)
    try:
        if not url or not guard.version:
            raise ValueError
        async with asyncio.timeout(3), valkey.connect(url) as cache:
            if not await publish_guard(cache, guard):
                raise ValueError
    except (ValueError, RedisError, TimeoutError) as exc:
        raise LiteLLMAdminError(0, "护栏下发或回读失败") from exc


LENS_GUARD = register(
    ApprovalKind(
        type="lens_guard",
        target_type="lens_guard",
        payload_model=LensChange,
        submit_permission=("integration", "manage"),
        decide_permission=("integration", "manage"),
        snapshot=_snapshot,
        apply=_apply,
        project=CacheProjection(_publish),
        department_of=lambda _id: None,
    )
)


async def history(session: AsyncSession, url: str) -> list[LensHistory]:
    rows = (
        await session.execute(
            text("""
        SELECT a.id AS approval_id, a.created_at, a.target_id AS model, a.status,
            a.current AS before, a.payload AS change, g.version,
            coalesce(g.version=(SELECT max(v.version) FROM lens_guard v
              WHERE v.model=a.target_id),false) AS latest
        FROM approval a LEFT JOIN lens_guard g ON a.id=g.approval_id
        WHERE a.type='lens_guard' AND (
          a.id IN (SELECT id FROM approval WHERE type='lens_guard'
                   ORDER BY created_at DESC LIMIT 100)
          OR a.status IN ('pending','approved')
          OR g.version=(SELECT max(v.version) FROM lens_guard v WHERE v.model=a.target_id)
        ) ORDER BY a.created_at DESC
    """)
        )
    ).mappings()
    items = [LensHistory.model_validate(r) for r in rows]
    current = [item for item in items if item.latest]
    if current:
        try:
            async with asyncio.timeout(2), valkey.connect(url) as client:
                values = await client.hmget(GUARDS, [i.model for i in current])
            for item, raw in zip(current, values, strict=True):
                item.deployed = raw is not None and LensGuard.model_validate_json(raw) == LensGuard(
                    model=item.model, version=item.version or 0, rules=item.change.rules
                )
        except (ValueError, RedisError, TimeoutError):
            pass
    return items
