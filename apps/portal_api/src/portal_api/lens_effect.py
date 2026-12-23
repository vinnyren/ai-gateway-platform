"""核查已下发护栏的实际命中和前后指标。按生效时间切分，窗口止于下一个版本。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit
from portal_api.api.deps import ActorDep, SessionDep
from portal_api.api.lens_routes import _log
from portal_api.lens_eval import LensInput
from portal_api.lens_quality import Note

router = APIRouter()


class LensWindow(BaseModel):
    calls: int = 0
    rejected: int = 0
    failed: int = 0
    p95: float | None = None
    metered: int = 0
    priced: int = 0
    cost: float | None = None
    evaluations: int = 0
    quality: float | None = None
    labels: int = 0
    reviewed: float | None = None


class EffectSnapshot(BaseModel):
    model: str
    version: int
    start: datetime
    applied_at: datetime
    end: datetime
    superseded: bool
    before: LensWindow
    after: LensWindow
    missing: list[str]
    direction: str


class EffectReview(BaseModel):
    id: int
    actor: str
    reason: str
    created_at: datetime
    report: EffectSnapshot


class EffectBoard(BaseModel):
    current: EffectSnapshot
    history: list[EffectReview]


class EffectNote(LensInput):
    reason: Note


_GATEWAY = """
   SELECT occurred_at>=fromUnixTimestamp64Milli({mid:Int64}) current,
     count() calls,countIf(startsWith(error_code,'lens_guard_')) rejected,
     countIf(NOT succeeded AND NOT startsWith(error_code,'lens_guard_')) failed,
     quantileExactOrNullIf(0.95)(duration_ms,NOT startsWith(error_code,'lens_guard_')) p95
   FROM request_trace FINAL WHERE kind='request' AND model={model:String}
      AND occurred_at>=fromUnixTimestamp64Milli({start:Int64})
      AND occurred_at<fromUnixTimestamp64Milli({end:Int64}) GROUP BY current
"""
_USAGE = """
   SELECT occurred_at>=fromUnixTimestamp64Milli({mid:Int64}) current,
      count() metered,countIf(cost_reported) priced,avgOrNullIf(cost_micros,cost_reported) cost
   FROM usage_event FINAL WHERE model={model:String}
      AND occurred_at>=fromUnixTimestamp64Milli({start:Int64})
      AND occurred_at<fromUnixTimestamp64Milli({end:Int64}) GROUP BY current
"""


async def snapshot(session: AsyncSession, ch: ClickHouse | None, approval: UUID) -> EffectSnapshot:
    row = (
        await session.execute(
            text("""
        SELECT g.model,g.version,a.applied_at,a.payload->'proposal'->'signal'->>'kind' signal,
            (SELECT min(b.applied_at) FROM approval b JOIN lens_guard h ON h.approval_id=b.id
             WHERE h.model=g.model AND h.version>g.version AND b.status='applied') AS next_version
        FROM lens_guard g JOIN approval a ON g.approval_id=a.id
        WHERE a.id=:id AND a.status='applied' AND a.applied_at IS NOT NULL
    """),
            {"id": approval},
        )
    ).first()
    if not row:
        raise HTTPException(404, "只能核查已下发的护栏")
    mid = row.applied_at
    end = min(mid + timedelta(hours=24), row.next_version or datetime.now(UTC))
    start = mid - (end - mid)
    values: dict[bool, dict[str, float | None]] = {False: {}, True: {}}
    missing = []
    args = {k: int(t.timestamp() * 1000) for k, t in (("start", start), ("mid", mid), ("end", end))}
    for source, sql in (("网关入口", _GATEWAY), ("计量明细", _USAGE)):
        if not ch:
            missing.append(source)
            continue
        try:
            for entry in await ch.query(sql, {**args, "model": row.model}):
                side = bool(entry.pop("current"))
                values[side].update(entry)
        except (ClickHouseError, httpx.HTTPError):
            missing.append(source)
    params = {"start": start, "mid": mid, "end": end, "model": row.model}
    for r in await session.execute(
        text("""
        SELECT created_at>=:mid present,count(*) samples,
               avg(CAST(report->'candidate'->>'quality' AS float)) quality
        FROM lens_eval WHERE created_at>=:start AND created_at<:end
          AND report->'candidate'->>'model'=:model GROUP BY present
    """),
        params,
    ):
        values[r.present].update(evaluations=r.samples, quality=r.quality)
    for r in await session.execute(
        text("""
        SELECT l.created_at>=:mid present,count(*) samples,avg(l.score) score
        FROM lens_label l JOIN channel c ON c.id=l.channel_id WHERE c.model=:model
          AND l.created_at>=:start AND l.created_at<:end GROUP BY present
    """),
        params,
    ):
        values[r.present].update(labels=r.samples, reviewed=r.score)
    a, b = [LensWindow.model_validate(values[x]) for x in (False, True)]
    return EffectSnapshot(
        model=row.model,
        version=row.version,
        start=start,
        applied_at=mid,
        end=end,
        superseded=row.next_version is not None,
        before=a,
        after=b,
        missing=missing,
        direction=compare(row.signal, a, b),
    )


def compare(kind: str | None, a: LensWindow, b: LensWindow) -> str:
    def metric(w: LensWindow) -> float | None:
        accepted = w.calls - w.rejected
        if kind == "latency":
            return w.p95 if accepted >= 3 else None
        if kind == "cost":
            return w.cost if w.priced >= 3 and w.priced == w.metered else None
        if kind == "failure":
            return w.failed / accepted if accepted >= 3 else None
        return None

    if not kind:
        return "回滚观察，按各项数据复核"
    if kind == "quality":
        return "质量需复跑同批数据集，核对人工标注"
    left, right = metric(a), metric(b)
    if left is None or right is None:
        return "样本不足，暂不判定"
    if left == right:
        return "原信号指标持平"
    return "原信号指标改善" if right < left else "原信号指标恶化"


@router.get("/effects/{approval_id}")
async def effect_board(
    approval_id: UUID, request: Request, session: SessionDep, actor: ActorDep
) -> EffectBoard:
    report = await snapshot(session, request.app.state.clickhouse, approval_id)
    rows = await session.execute(
        text("""
       SELECT * FROM lens_effect WHERE approval_id=:id ORDER BY id DESC LIMIT 20
    """),
        {"id": approval_id},
    )
    result = EffectBoard(
        current=report, history=[EffectReview.model_validate(r) for r in rows.mappings()]
    )
    await _log(session, actor, "effect", str(approval_id), version=report.version)
    return result


@router.post("/effects/{approval_id}", status_code=201)
async def confirm(
    approval_id: UUID, body: EffectNote, request: Request, session: SessionDep, actor: ActorDep
) -> int:
    report = await snapshot(session, request.app.state.clickhouse, approval_id)
    key = await session.scalar(
        text("""
       INSERT INTO lens_effect(approval_id,actor,reason,report)
       VALUES(:id,:actor,:note,CAST(:report AS jsonb)) RETURNING id
    """),
        {
            "id": approval_id,
            "actor": actor.subject,
            "note": body.reason,
            "report": report.model_dump_json(),
        },
    )
    await audit.append(
        session,
        actor,
        "lens.assess",
        "lens_effect",
        str(key),
        after={"approval_id": approval_id, "version": report.version, "result": report.direction},
        note=body.reason,
    )
    await session.commit()
    return int(key)
