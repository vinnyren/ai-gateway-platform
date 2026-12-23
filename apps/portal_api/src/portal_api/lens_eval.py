"""版本固定、同一批合成样例的双臂评测。只存匹配结果和指标，不保存模型原始输出。"""

import asyncio
import json
import math
import os
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit
from portal_api.lens_traces import TraceId, validate_text

Label = Annotated[str, Field(pattern=r"^[\w.:/+-]{1,96}$"), AfterValidator(validate_text)]
Sample = Annotated[str, Field(min_length=1, max_length=1024), AfterValidator(validate_text)]
RowId = Annotated[int, Field(gt=0, le=9007199254740991)]


class LensInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PromptDraft(LensInput):
    name: Annotated[str, Field(pattern=r"^[\w.+-]{1,96}$"), AfterValidator(validate_text)]
    model: Label
    temperature: float = Field(ge=0, le=2)
    template: Annotated[
        str, Field(max_length=4096, pattern=r"\{\{input\}\}"), AfterValidator(validate_text)
    ]


class LensPrompt(PromptDraft):
    id: int
    version: int
    active: bool
    created_at: datetime


class LensPublish(LensInput):
    prompt_id: RowId
    # 必须指明发起操作时看到的线上版本，首发为空。
    previous_id: RowId | None


class CaseDraft(LensInput):
    dataset: Label
    sample: Sample
    expected: Sample
    trace_id: TraceId | None = None


class LensCase(CaseDraft):
    id: int


class LensAnswer(LensInput):
    answer: str = Field(max_length=4096)
    duration_ms: int = Field(ge=0, le=86400000)
    cost_micros: int | None = Field(ge=0, le=10**12)


class LensPair(LensInput):
    case_id: RowId
    baseline: LensAnswer
    candidate: LensAnswer


class LensExperiment(LensInput):
    dataset: Label
    baseline_id: RowId
    candidate_id: RowId
    mode: Literal["offline", "gateway"]
    pairs: list[LensPair] = Field(default_factory=list, max_length=100)
    min_quality: int = Field(ge=0, le=100)
    max_p95_ms: int | None = Field(default=None, ge=1, le=86400000)
    max_cost_micros: int | None = Field(default=None, ge=0, le=10**14)


class LensScore(BaseModel):
    model: str
    quality: float
    p95_ms: int
    cost_micros: int | None
    misses: list[int]


class LensReport(BaseModel):
    baseline: LensScore
    candidate: LensScore
    case_ids: list[int]
    passed: bool
    reasons: list[str]
    min_quality: int
    max_p95_ms: int | None
    max_cost_micros: int | None


class LensEval(BaseModel):
    id: int
    created_at: datetime
    dataset: str
    mode: str
    baseline_id: int
    candidate_id: int
    report: LensReport


class LensLab(BaseModel):
    prompts: list[LensPrompt]
    cases: list[LensCase]
    runs: list[LensEval]
    gateway_models: list[str]


_PROMPTS = """
    SELECT p.*, coalesce(p.id=(
        SELECT q.id FROM lens_release r JOIN lens_prompt q ON r.prompt_id=q.id
        WHERE q.name=p.name ORDER BY r.id DESC LIMIT 1
    ),false) AS active FROM lens_prompt p
"""


async def lab(session: AsyncSession) -> LensLab:
    # 每个数据集最多 100 个样例，按整组加载，避免只显示部分样例。
    prompts = (
        (await session.execute(text(_PROMPTS + " ORDER BY p.id DESC LIMIT 1000"))).mappings().all()
    )
    cases = (
        (
            await session.execute(
                text("""SELECT * FROM lens_case WHERE dataset IN (
            SELECT dataset FROM lens_case GROUP BY dataset ORDER BY max(id) DESC LIMIT 100
        ) ORDER BY id""")
            )
        )
        .mappings()
        .all()
    )
    runs = (
        await session.execute(text("SELECT * FROM lens_eval ORDER BY id DESC LIMIT 30"))
    ).mappings()
    return LensLab(
        prompts=[LensPrompt.model_validate(p) for p in prompts],
        cases=[LensCase.model_validate(c) for c in cases],
        runs=[LensEval.model_validate(r) for r in runs],
        gateway_models=gateway_models(),
    )


async def save_prompt(session: AsyncSession, body: PromptDraft) -> int:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 403))"), {"name": body.name}
    )
    result = await session.scalar(
        text("""
        INSERT INTO lens_prompt (name, version, model, temperature, template)
        SELECT :name, coalesce(max(version),0)+1,:model,:temperature,:template
        FROM lens_prompt WHERE name=:name RETURNING id
    """),
        body.model_dump(),
    )
    return int(result)


async def publish(session: AsyncSession, body: LensPublish) -> None:
    name = await session.scalar(
        text("SELECT name FROM lens_prompt WHERE id=:id"), {"id": body.prompt_id}
    )
    if not name:
        raise HTTPException(404, "版本不存在")
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 403))"), {"name": name}
    )
    previous = await session.scalar(
        text("""
        SELECT p.id FROM lens_release r JOIN lens_prompt p ON p.id=r.prompt_id
        WHERE p.name=:name ORDER BY r.id DESC LIMIT 1
    """),
        {"name": name},
    )
    if previous != body.previous_id or previous == body.prompt_id:
        raise HTTPException(409, "线上版本已变化，请刷新后重试")
    await session.execute(
        text("INSERT INTO lens_release (prompt_id) VALUES (:id)"), {"id": body.prompt_id}
    )


async def resolve(session: AsyncSession, name: str) -> LensPrompt:
    row = (
        (
            await session.execute(
                text(
                    _PROMPTS
                    + """
        WHERE p.name=:name AND p.id=(SELECT q.id FROM lens_release r
          JOIN lens_prompt q ON r.prompt_id=q.id WHERE q.name=:name ORDER BY r.id DESC LIMIT 1)
    """
                ),
                {"name": name},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise HTTPException(404, "尚未发布该模板")
    return LensPrompt.model_validate(row)


async def save_case(session: AsyncSession, body: CaseDraft) -> int:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:dataset, 404))"),
        {"dataset": body.dataset},
    )
    count = await session.scalar(
        text("SELECT count(*) FROM lens_case WHERE dataset=:dataset"), {"dataset": body.dataset}
    )
    if count >= 100:
        raise HTTPException(422, "每个数据集最多 100 条样例")
    result = await session.scalar(
        text("""
        INSERT INTO lens_case (dataset,sample,expected,trace_id)
        VALUES (:dataset,:sample,:expected,:trace_id)
        ON CONFLICT DO NOTHING RETURNING id
    """),
        body.model_dump(),
    )
    if result is None:
        raise HTTPException(409, "数据集已有该输入")
    return int(result)


async def reserve(
    session: AsyncSession, actor: audit.Actor, calls: int, action: str, **ids: int | str
) -> None:
    """全站 UTC 自然日调用次数上限。先原子占用再提交，失败不自动退回不确定的计费次数。"""
    if not calls:
        return
    try:
        limit = int(os.getenv("PORTAL_LENS_DAILY_CALLS", "100"))
    except ValueError:
        limit = 0
    if not calls <= limit <= 1000000:
        raise HTTPException(429, "评测调用次数超过每日限额")
    count = await session.scalar(
        text("""
        INSERT INTO lens_quota(day,calls) VALUES (timezone('UTC',now())::date,:n)
        ON CONFLICT(day) DO UPDATE SET calls=lens_quota.calls+EXCLUDED.calls
        WHERE lens_quota.calls+EXCLUDED.calls<=:maximum RETURNING calls
    """),
        {"n": calls, "maximum": limit},
    )
    if count is None:
        raise HTTPException(429, "今日评测调用余量不足")
    await audit.append(session, actor, action, "lens", "platform", after={"calls": calls, **ids})
    await session.commit()


def gateway_models() -> list[str]:
    url = urlsplit(os.getenv("PORTAL_LENS_GATEWAY_URL", ""))
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.query
        or url.fragment
        or not os.getenv("PORTAL_LENS_GATEWAY_KEY")
        or os.getenv("PORTAL_LENS_GATEWAY_KEY") == os.getenv("PORTAL_LITELLM_MASTER_KEY")
    ):
        return []
    return [s.strip() for s in os.getenv("PORTAL_LENS_MODELS", "").split(",") if s.strip()]


async def invoke(model: str, message: str, temperature: float = 0) -> LensAnswer:
    """仅允许服务端配置的专用预算 Key，禁重定向及自动重试，输出不入审计。"""
    if model not in gateway_models():
        raise HTTPException(422, "模型未加入评测白名单")
    url = os.environ["PORTAL_LENS_GATEWAY_URL"].rstrip("/") + "/v1/chat/completions"
    key = os.environ["PORTAL_LENS_GATEWAY_KEY"]
    start = time.monotonic()
    try:
        async with (
            asyncio.timeout(20),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=18) as client,
            client.stream(
                "POST",
                url,
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": model,
                    "temperature": temperature,
                    "max_tokens": 256,
                    "messages": [{"role": "user", "content": message}],
                },
            ) as response,
        ):
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 262144:
                    raise ValueError
            answer = json.loads(raw)["choices"][0]["message"]["content"]
            cost = response.headers.get("x-litellm-response-cost")
            amount = None
            if cost is not None:
                value = Decimal(cost)
                if not value.is_finite() or not 0 <= value <= 1000000:
                    raise ValueError
                amount = round(value * 1000000)
            return LensAnswer(
                answer=answer,
                duration_ms=round((time.monotonic() - start) * 1000),
                cost_micros=amount,
            )
    except (
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        InvalidOperation,
        OverflowError,
        RecursionError,
    ) as exc:
        raise HTTPException(502, "网关调用失败，可能已计费，请核对预算和响应契约") from exc


def _score(model: str, cases: list[LensCase], answers: list[LensAnswer]) -> LensScore:
    misses = [c.id for c, a in zip(cases, answers, strict=True) if a.answer.strip() != c.expected]
    costs = [a.cost_micros for a in answers if a.cost_micros is not None]
    return LensScore(
        model=model,
        quality=round(100 * (1 - len(misses) / len(cases)), 4),
        p95_ms=sorted(a.duration_ms for a in answers)[math.ceil(0.95 * len(cases)) - 1],
        cost_micros=sum(costs) if len(costs) == len(cases) else None,
        misses=misses,
    )


async def evaluate(session: AsyncSession, body: LensExperiment, actor: audit.Actor) -> LensEval:
    rows = (
        await session.execute(
            text("SELECT * FROM lens_case WHERE dataset=:dataset ORDER BY id"),
            {"dataset": body.dataset},
        )
    ).mappings()
    cases = [LensCase.model_validate(r) for r in rows]
    prompts = (
        await session.execute(
            text(_PROMPTS + " WHERE p.id IN (:a,:b)"),
            {"a": body.baseline_id, "b": body.candidate_id},
        )
    ).mappings()
    by_id = {r["id"]: LensPrompt.model_validate(r) for r in prompts}
    a, b = by_id.get(body.baseline_id), by_id.get(body.candidate_id)
    if not cases or not a or not b or a.id == b.id:
        raise HTTPException(422, "请选择非空数据集和两个不同版本")
    pairs = body.pairs
    if body.mode == "gateway":
        if pairs or len(cases) > 20 or any(p.model not in gateway_models() for p in (a, b)):
            raise HTTPException(422, "在线评测仅允许白名单模型及最多 20 条样例，不可导入结果")
        await reserve(
            session, actor, 2 * len(cases), "lens.evaluation_start", baseline=a.id, candidate=b.id
        )
        pairs = []
        for case in cases:
            outputs = []
            for p in (a, b):
                inputs = p.template.replace("{{input}}", case.sample)
                outputs.append(await invoke(p.model, inputs, p.temperature))
            pairs.append(LensPair(case_id=case.id, baseline=outputs[0], candidate=outputs[1]))
    if [r.case_id for r in pairs] != [c.id for c in cases]:
        raise HTTPException(422, "请按样例编号升序提供全部配对结果")
    first = _score(a.model, cases, [r.baseline for r in pairs])
    second = _score(b.model, cases, [r.candidate for r in pairs])
    reasons = []
    if second.quality < max(first.quality, body.min_quality):
        reasons.append("质量低于基线或通过阈值")
    if body.max_p95_ms is not None and second.p95_ms > body.max_p95_ms:
        reasons.append("延迟超限")
    if body.max_cost_micros is not None and (
        second.cost_micros is None or second.cost_micros > body.max_cost_micros
    ):
        reasons.append("成本缺失或超限")
    report = LensReport(
        baseline=first,
        candidate=second,
        case_ids=[c.id for c in cases],
        reasons=reasons,
        passed=not reasons,
        min_quality=body.min_quality,
        max_cost_micros=body.max_cost_micros,
        max_p95_ms=body.max_p95_ms,
    )
    row = (
        (
            await session.execute(
                text("""
        INSERT INTO lens_eval (dataset,baseline_id,candidate_id,mode,report)
        VALUES (:dataset,:baseline_id,:candidate_id,:mode,CAST(:report AS jsonb))
        RETURNING *
    """),
                body.model_dump(exclude={"pairs"}) | {"report": report.model_dump_json()},
            )
        )
        .mappings()
        .one()
    )
    return LensEval.model_validate(row)


class LensGate(BaseModel):
    evaluation_id: int | None
    candidate_id: int | None
    passed: bool
    reasons: list[str]


async def check_gate(
    session: AsyncSession,
    sha: str,
    dataset: str,
    baseline_id: int,
    min_quality: int,
    max_p95_ms: int,
    max_cost_micros: int,
) -> LensGate:
    """只读 CI 检查，必须是当前提交最新候选版本、完整样例和真实网关结果。"""
    row = (
        (
            await session.execute(
                text("""
        SELECT e.* FROM lens_eval e
        WHERE e.dataset=:dataset AND e.baseline_id=:baseline AND e.mode='gateway'
        AND e.candidate_id=(SELECT id FROM lens_prompt WHERE name=:name
                            ORDER BY version DESC LIMIT 1)
        ORDER BY e.id DESC LIMIT 1
    """),
                {"dataset": dataset, "baseline": baseline_id, "name": "pr-" + sha},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return LensGate(
            evaluation_id=None,
            candidate_id=None,
            passed=False,
            reasons=["未找到与提交、基线和数据集匹配的在线评测"],
        )
    result = LensEval.model_validate(row)
    cases = await session.scalars(
        text("SELECT id FROM lens_case WHERE dataset=:name ORDER BY id"), {"name": dataset}
    )
    reasons = result.report.reasons.copy()
    if list(cases) != result.report.case_ids:
        reasons.append("评测后样例集已变更")
    score = result.report.candidate
    if score.quality < min_quality:
        reasons.append("未达到 CI 最低正确率")
    if score.p95_ms > max_p95_ms:
        reasons.append("超过 CI P95 上限")
    if score.cost_micros is None or score.cost_micros > max_cost_micros:
        reasons.append("缺失成本或超过 CI 成本上限")
    return LensGate(
        evaluation_id=result.id,
        candidate_id=result.candidate_id,
        passed=not reasons,
        reasons=reasons,
    )
