"""分批调查、并行评审、模式归并和证据复验。仅保存重新读取后仍能验证的引用。"""

import asyncio
import json
from collections import defaultdict
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse
from portal_api import audit, lens_eval
from portal_api.lens_eval import Label, LensInput
from portal_api.lens_traces import LensSpan, SpanId, TraceId, recent, steps

Category = Literal["error", "slow", "loop", "quality", "safety"]


class SignalDraft(LensInput):
    trace_id: TraceId
    span_id: SpanId
    category: Category


class LensSignal(SignalDraft):
    id: int
    created_at: datetime
    model: str


class LensRule(LensInput):
    hours: int = Field(ge=1, le=336)
    slow_ms: int = Field(ge=1, le=86400000)
    model: Label | Literal[""]


class LensReview(LensRule):
    reviewer: Label | None = None


class LensSchedule(LensRule):
    id: int
    next_run: datetime
    last_failure: datetime | None
    enabled: bool


class LensEvidence(BaseModel):
    trace_id: TraceId
    span_id: SpanId
    signal_id: int
    duration_ms: int | None
    error: str


class LensFinding(BaseModel):
    category: Category
    model: str
    operation: str
    occurrences: int
    evidence: list[LensEvidence]


class LensInvestigation(LensReview):
    id: int
    created_at: datetime
    schedule_id: int | None
    reviewed: int
    truncated: bool
    findings: list[LensFinding]


class LensReviews(BaseModel):
    schedules: list[LensSchedule]
    investigations: list[LensInvestigation]
    reviewers: list[str]


async def reviews(session: AsyncSession) -> LensReviews:
    rows = (await session.execute(text("SELECT * FROM lens_schedule ORDER BY id DESC"))).mappings()
    reports = (
        await session.execute(text("SELECT * FROM lens_investigation ORDER BY id DESC LIMIT 30"))
    ).mappings()
    return LensReviews(
        schedules=[LensSchedule.model_validate(r) for r in rows],
        investigations=[LensInvestigation.model_validate(r) for r in reports],
        reviewers=lens_eval.gateway_models(),
    )


async def schedule(session: AsyncSession, body: LensRule) -> LensSchedule:
    result = (
        (
            await session.execute(
                text("""
        INSERT INTO lens_schedule (hours,slow_ms,model) VALUES (:hours,:slow_ms,:model)
        ON CONFLICT DO NOTHING RETURNING *
    """),
                body.model_dump(),
            )
        )
        .mappings()
        .first()
    )
    if result is None:
        raise HTTPException(409, "已有相同规则，请查看现有任务")
    return LensSchedule.model_validate(result)


async def toggle(session: AsyncSession, job_id: int, enabled: bool) -> LensSchedule:
    result = (
        (
            await session.execute(
                text("""
        UPDATE lens_schedule SET enabled=:enabled, next_run=now()
        WHERE id=:id RETURNING *
    """),
                {"enabled": enabled, "id": job_id},
            )
        )
        .mappings()
        .first()
    )
    if result is None:
        raise HTTPException(404, "任务不存在")
    return LensSchedule.model_validate(result)


async def signals(session: AsyncSession) -> list[LensSignal]:
    rows = (
        await session.execute(text("SELECT * FROM lens_signal ORDER BY id DESC LIMIT 200"))
    ).mappings()
    return [LensSignal.model_validate(r) for r in rows]


async def record(session: AsyncSession, span: LensSpan, category: Category) -> LensSignal:
    values = {
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "category": category,
        "model": span.model,
    }
    row = (
        (
            await session.execute(
                text("""
        INSERT INTO lens_signal (trace_id,span_id,category,model)
        VALUES (:trace_id,:span_id,:category,:model)
        ON CONFLICT DO NOTHING RETURNING *
    """),
                values,
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        row = (
            (
                await session.execute(
                    text("""
            SELECT * FROM lens_signal WHERE trace_id=:trace_id AND span_id=:span_id
            AND category=:category AND model=:model
        """),
                    values,
                )
            )
            .mappings()
            .one()
        )
    return LensSignal.model_validate(row)


def _rules(spans: list[LensSpan], rule: LensReview) -> list[tuple[Category, LensSpan]]:
    observations: list[tuple[Category, LensSpan]] = []
    counts: dict[str, int] = defaultdict(int)
    for step in spans:
        if step.failed:
            observations.append(("error", step))
        if step.duration_ms is not None and step.duration_ms >= rule.slow_ms:
            observations.append(("slow", step))
        if step.tool:
            counts[step.tool] += 1
            if counts[step.tool] == 3:
                observations.append(("loop", step))
    return observations


async def _review(
    spans: list[LensSpan], rule: LensReview, capacity: asyncio.Semaphore
) -> list[tuple[Category, LensSpan]]:
    observations = _rules(spans, rule)
    if not rule.reviewer or not observations:
        return observations
    # 评审器只见候选编号与数值，返回最有排查价值的候选编号。不能生成证据、执行代码。
    facts = [
        (i, cat, s.operation, s.duration_ms, s.failed)
        for i, (cat, s) in enumerate(observations[:32])
    ]
    prompt = (
        "你是运行评审员。选出最值得排查的异常，按优先级仅输出非空 JSON 编号数组。"
        "各项为编号、异常、步骤类型、毫秒、失败标记。" + json.dumps(facts)
    )
    async with capacity:
        response = await lens_eval.invoke(rule.reviewer, prompt)
    try:
        picks = json.loads(response.answer)
        if (
            not isinstance(picks, list)
            or not picks
            or any(type(i) is not int or not 0 <= i < len(facts) for i in picks)
        ):
            raise ValueError
        return [observations[i] for i in dict.fromkeys(picks)]
    except (ValueError, RecursionError) as exc:
        raise HTTPException(502, "评审模型未返回有效的证据编号") from exc


async def investigate(
    session: AsyncSession,
    ch: ClickHouse,
    rule: LensReview,
    actor: audit.Actor,
    schedule_id: int | None = None,
) -> LensInvestigation:
    if rule.reviewer and rule.reviewer not in lens_eval.gateway_models():
        raise HTTPException(422, "请使用授权的评审模型")
    limit = 20 if rule.reviewer else 1000
    traces = await recent(ch, hours=rule.hours, model=rule.model, limit=limit + 1)
    capacity = asyncio.Semaphore(4)
    grouped: dict[tuple[Category, str, str], list[LensSpan]] = defaultdict(list)
    reviewed = 0
    for offset in range(0, min(len(traces), limit), 60):
        ids = [r.trace_id for r in traces[offset : min(offset + 60, limit)]]
        original = await steps(ch, ids)
        per_trace: dict[str, list[LensSpan]] = defaultdict(list)
        for s in original:
            per_trace[s.trace_id].append(s)
        reviewed += len(per_trace)
        if rule.reviewer:
            calls = sum(bool(_rules(group, rule)) for group in per_trace.values())
            await lens_eval.reserve(
                session, actor, calls, "lens.review_start", reviewer=rule.reviewer
            )
        candidates = await asyncio.gather(
            *(_review(v, rule, capacity) for v in per_trace.values()), return_exceptions=True
        )
        proposed = []
        for row in candidates:
            if isinstance(row, BaseException):
                raise row
            proposed.extend(row)
        if not proposed:
            continue
        # 回查完整上下文，步骤被覆盖、过期或不再满足重复调用条件时丢弃引用。
        current: dict[str, list[LensSpan]] = defaultdict(list)
        for s in await steps(ch, sorted({s.trace_id for _, s in proposed})):
            current[s.trace_id].append(s)
        verified = {
            (cat, s.trace_id, s.span_id): s
            for group in current.values()
            for cat, s in _rules(group, rule)
        }
        for cat, s in proposed:
            if verified.get((cat, s.trace_id, s.span_id)) == s:
                grouped[(cat, s.model, s.operation)].append(s)

    findings = []
    top = sorted(grouped.items(), key=lambda pair: len(pair[1]), reverse=True)
    for (category, model, operation), items in top[:30]:
        refs = []
        for item in items[:5]:
            signal = await record(session, item, category)
            refs.append(
                LensEvidence(
                    trace_id=item.trace_id,
                    span_id=item.span_id,
                    signal_id=signal.id,
                    duration_ms=item.duration_ms,
                    error=item.error,
                )
            )
        findings.append(
            LensFinding(
                category=category,
                model=model,
                operation=operation,
                occurrences=len(items),
                evidence=refs,
            )
        )
    result = (
        (
            await session.execute(
                text("""
        INSERT INTO lens_investigation (schedule_id,hours,slow_ms,model,reviewer,
            reviewed,truncated,findings)
        VALUES (:schedule_id,:hours,:slow_ms,:model,:reviewer,
            :reviewed,:truncated,CAST(:findings AS jsonb)) RETURNING *
    """),
                rule.model_dump()
                | {
                    "schedule_id": schedule_id,
                    "reviewed": reviewed,
                    "truncated": len(traces) > limit or len(top) > 30,
                    "findings": json.dumps([f.model_dump() for f in findings]),
                },
            )
        )
        .mappings()
        .one()
    )
    return LensInvestigation.model_validate(result)
