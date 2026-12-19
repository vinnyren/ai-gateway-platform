"""Lens 内部视图。PG 拥有归属与权限，ClickHouse 提供已发生的成本与可复核的证据。"""

import hashlib
import re
from collections import Counter, defaultdict
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import select, text

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit
from portal_api.api.deps import INTERNAL_CONTROL, ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.traffic_routes import _REF
from portal_api.auth import STAFF_REALM
from portal_api.authz import allowed
from portal_api.models import Channel, Department, Employee, Project

router = APIRouter(prefix="/api/v1/lens/internal-view", dependencies=INTERNAL_CONTROL)


class Allocation(BaseModel):
    team: str
    person: str
    project: str
    model: str
    category: str
    channel: str
    cost: int
    tokens: int
    calls: int
    incomplete: int
    trace: str = ""
    failed: int
    scenario_saving: int = 0
    alternative: str = ""


class Pattern(BaseModel):
    fingerprint: str
    steps: list[str]
    sessions: int
    evidence: list[str]
    incomplete: int
    cost: int


class InternalLens(BaseModel):
    rows: list[Allocation]
    patterns: list[Pattern]
    personal: bool
    window: int


class Finding(BaseModel):
    id: int
    trace_id: str
    model: str
    category: str


async def _access(request: Request, session: SessionDep, principal: PrincipalDep) -> bool:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工")
    roles = await require(request, session, principal, None, "observability", "read")
    return allowed(request.app.state.enforcer, roles, "cost_report", "read")


def _alias(kind: str, key: str) -> str:
    if not key:
        return "未归属"
    return kind + " · " + hashlib.sha256(key.encode()).hexdigest()[:8]


def alternatives(items: list[Allocation]) -> None:
    """相同模型的渠道间，每百万 Token 实际成本对比。不把异常、缺报或计次的用量列入。"""
    rates: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for row in items:
        if (
            row.category not in ("大模型对话", "小模型对话")
            or row.incomplete
            or row.failed
            or not row.tokens
        ):
            continue
        total = rates[row.model, row.channel]
        total[0] += row.cost
        total[1] += row.tokens
    for row in items:
        if (
            row.category not in ("大模型对话", "小模型对话")
            or row.failed
            or row.incomplete
            or not row.tokens
        ):
            continue
        choices = [
            (row.cost - c * row.tokens // n, k)
            for (m, k), (c, n) in rates.items()
            if m == row.model and k != row.channel
        ]
        if choices and max(choices)[0] > 0:
            row.scenario_saving, row.alternative = max(choices)


def patterns(events: list[dict[str, Any]]) -> list[Pattern]:
    grouped: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for r in events:
        steps = tuple(r["steps"])
        if 2 <= len(steps) <= 30 and all(re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", s) for s in steps):
            grouped[steps].append(r)
    result = []
    for steps, group in grouped.items():
        if len(group) < 2:
            continue
        result.append(
            Pattern(
                fingerprint=hashlib.sha256("/".join(steps).encode()).hexdigest()[:24],
                steps=list(steps),
                sessions=len(group),
                evidence=[row["trace"] for row in group[:5]],
                cost=sum(int(r["amount"]) for r in group),
                incomplete=sum(int(r["missing"]) for r in group),
            )
        )
    return sorted(result, key=lambda row: (-row.sessions, row.fingerprint))[:50]


_WORKFLOW = """
 SELECT session_ref,argMin(trace_id,started_at) AS trace,
    arrayMap(x -> x.2,
    arraySort(x->(x.1,x.3),groupArrayIf((started_at,tool,span_id),tool!=''))) AS steps,
    sum(ifNull(cost_micros,0)) AS amount,
    countIf(operation='chat' AND cost_micros IS NULL) AS missing
 FROM lens_span FINAL
 WHERE started_at>=now64(3)-toIntervalDay({days:UInt8}) AND started_at<=now64(3)
 GROUP BY session_ref HAVING countIf(failed)=0 AND length(steps) BETWEEN 2 AND 30
 ORDER BY max(started_at) DESC LIMIT 3000
"""
# 用独立的汇总保留没有轨迹的用量，避免重试链引起成本膨胀。
_WINDOW = """principal_kind='department' AND occurred_at>=now64(3)-toIntervalDay({days:UInt8})
      AND occurred_at<=now64(3)"""
_GROUP = "principal_id,employee_id,project_id,model,channel_id"
_USAGE = f"""
 SELECT {_GROUP},count() AS calls, countIf(NOT succeeded) AS failed,
 sumIf(cost_micros,cost_reported=1) AS cost, countIf(ifNull(cost_reported,0)=0) AS incomplete,
 sum(input_tokens+output_tokens+reasoning_tokens+cache_read_tokens+cache_write_tokens) AS tokens
 FROM usage_event FINAL WHERE {_WINDOW}
 GROUP BY {_GROUP} ORDER BY cost DESC LIMIT 5001
"""
_EVIDENCE = f"""
 SELECT {_GROUP},argMax({_REF},occurred_at) AS ref FROM request_trace FINAL
 WHERE {_WINDOW} AND kind='attempt' GROUP BY {_GROUP} ORDER BY max(occurred_at) DESC LIMIT 5000
"""


async def _data(request: Request, days: int, sql: str) -> list[dict[str, Any]]:
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "未配置会话存储")
    try:
        return await ch.query(sql, {"days": days})
    except (ClickHouseError, httpx.HTTPError) as exc:
        raise HTTPException(503, "无法读取会话，请检查分析库与版本") from exc


@router.get("")
async def overview(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    principal: PrincipalDep,
    days: int = Query(7, ge=1, le=14),
) -> InternalLens:
    personal = await _access(request, session, principal)
    usage = await _data(request, days, _USAGE)
    if len(usage) > 5000:
        raise HTTPException(422, "超过五千组，请缩小日期范围")

    def identity(row: dict[str, Any]) -> tuple[str, ...]:
        return tuple(row[key] for key in _GROUP.split(","))

    links = {identity(r): r["ref"] for r in await _data(request, days, _EVIDENCE)}
    workflows = patterns(await _data(request, days, _WORKFLOW))
    teams, people, projects = {}, {}, {}
    if personal:
        teams = {str(d.id): d.name for d in await session.scalars(select(Department))}
        people = {str(e.id): e.display_name for e in await session.scalars(select(Employee))}
        projects = {str(p.id): p.name for p in await session.scalars(select(Project))}
        for labels in (teams, people, projects):
            counts = Counter(labels.values())
            for key, label in labels.items():
                if counts[label] > 1:
                    labels[key] = label + " · " + key[:8]
    kinds = {
        "large_chat": "大模型对话",
        "small_chat": "小模型对话",
        "embedding": "向量检索",
        "rerank": "文档重排",
    }
    channels = {
        c.name: kinds.get(c.model_kind.value, "其他")
        for c in await session.scalars(select(Channel))
    }
    items = []
    for r in usage:
        dept, emp, project, model, chan = identity(r)
        items.append(
            Allocation(
                team=teams.get(dept, _alias("部门", dept)),
                person=people.get(emp, _alias("成员", emp)),
                project=projects.get(project, _alias("项目", project)),
                model=model,
                channel=chan,
                category=channels.get(chan, "其他"),
                cost=r["cost"],
                tokens=r["tokens"],
                calls=r["calls"],
                failed=r["failed"],
                incomplete=r["incomplete"],
                trace=links.get(identity(r), ""),
            )
        )
    alternatives(items)
    await audit.append(
        session,
        actor,
        "lens.internal",
        "lens_report",
        "organization",
        after={"days": days, "count": len(items), "names": personal},
    )
    await session.commit()
    return InternalLens(rows=items, patterns=workflows, personal=personal, window=days)


@router.get("/skills/{fingerprint}")
async def export_skill(
    fingerprint: str,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    days: int = Query(7, ge=1, le=14),
) -> Response:
    await _access(request, session, principal)
    choices = patterns(await _data(request, days, _WORKFLOW))
    found = next((r for r in choices if r.fingerprint == fingerprint), None)
    if not found:
        raise HTTPException(404, "样本已过期或流程不存在，请刷新")
    key = found.fingerprint[:10]
    content = [
        "---",
        "name: workflow-" + key,
        "description: 复用经过人工核对的多步工具调用流程，执行前确认当前用户的操作目标和权限。",
        "---",
        "",
        "# 重复工作流程",
        "",
        "确认任务范围、输入来源与输出格式。以下步骤从成功会话提取，工具名仅供匹配。",
        "每一步先检查可用工具、所需权限和参数，再核对输出是否满足下一步输入条件。失败时停止并报告。",
        "",
    ]
    content.extend(f"{n}. 核对并使用 `{tool}`，记录结果。" for n, tool in enumerate(found.steps, 1))
    content.extend(
        ["", "只能使用当前会话明确授权的数据与工具。提交前检查输出，移除凭据和个人信息。"]
    )
    await audit.append(
        session,
        actor,
        "lens.skill_export",
        "lens_report",
        fingerprint,
        after={"sessions": found.sessions},
    )
    await session.commit()
    return Response(
        "\n".join(content) + "\n",
        media_type="text/markdown",
        headers={
            "Content-Disposition": 'attachment; filename="SKILL.md"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/findings")
async def findings(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    signal: int | None = Query(None, gt=0),
) -> list[Finding]:
    await _access(request, session, principal)
    rows = await session.execute(
        text(
            "SELECT id,trace_id,category,model FROM lens_signal "
            "WHERE id=coalesce(CAST(:signal AS bigint),id) ORDER BY id DESC LIMIT 50"
        ),
        {"signal": signal},
    )
    data = [Finding.model_validate(dict(r)) for r in rows.mappings()]
    await audit.append(session, actor, "lens.findings", "lens_report", "signals")
    await session.commit()
    return data
