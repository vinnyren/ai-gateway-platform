"""定向保全临期轨迹和审计镜像的元数据。原始快照仅留在门户库。"""

import asyncio
import gzip
import hashlib
from dataclasses import dataclass

import httpx
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit
from portal_api.governance import RETENTION
from portal_api.retention_review import Hold

_MATCH = """
    AND toDate32(occurred_at, 'UTC') BETWEEN {since:Date32} AND {until:Date32}
"""
_SOURCES = {
    "request_trace": """
        SELECT kind,request_id,attempt_id,sequence,call_id,hold_id,
               principal_kind,principal_id,token_id,project_id,employee_id,
               model,channel_id,target_model,upstream_version,stream,stage,
               succeeded,error_code,occurred_at,duration_ms,first_byte_ms,schema_version,ingested_at
        FROM request_trace FINAL
        WHERE principal_kind={kind:String} AND principal_id={id:String}
    """
    + _MATCH
    + " ORDER BY occurred_at, request_id, kind, attempt_id",
    "audit_log": """
        SELECT id, occurred_at, actor, realm, action, resource_type, resource_id,
               request_id, prev_hash, hash
        FROM audit_log FINAL
        WHERE ((resource_type={kind:String} AND resource_id={id:String})
            OR (resource_type='content' AND {kind:String}='department'
                AND startsWith(resource_id, concat({id:String}, '/')))
            OR (resource_type='content_key'
                AND startsWith(resource_id, concat({kind:String}, '/', {id:String}, '/'))))
    """
    + _MATCH
    + " ORDER BY id",
}


@dataclass(frozen=True)
class Snapshot:
    source: str
    row_count: int
    sha256: str
    payload: bytes


async def capture(ch: ClickHouse | None, hold: Hold) -> list[Snapshot]:
    if not ch:
        raise HTTPException(503, "未配置用量库")
    snapshots = []
    raw = bytearray()

    def append(chunk: bytes) -> None:
        if len(raw) + len(chunk) > 16 * 1024**2:
            raise HTTPException(413, "单表快照超过 16 MiB，请按更小的日期范围另行保全")
        raw.extend(chunk)

    for source, sql in _SOURCES.items():
        raw.clear()
        try:
            await ch.export(
                sql,
                append,
                params={
                    "kind": hold.kind,
                    "id": str(hold.principal_id),
                    "since": hold.since.isoformat(),
                    "until": hold.until.isoformat(),
                },
            )
        except (ClickHouseError, httpx.HTTPError) as exc:
            raise HTTPException(503, "轨迹或审计镜像读取失败，未写入快照") from exc
        packed = await asyncio.to_thread(gzip.compress, bytes(raw), compresslevel=3, mtime=0)
        snapshots.append(
            Snapshot(source, raw.count(b"\n"), hashlib.sha256(raw).hexdigest(), packed)
        )
    return snapshots


async def save(
    session: AsyncSession, actor: audit.Actor, hold: Hold, snapshots: list[Snapshot], note: str
) -> None:
    event = await audit.append(
        session,
        actor,
        "governance.hold_capture",
        RETENTION,
        "capture",
        after={
            "hold_id": hold.id,
            "sources": [
                {"source": s.source, "rows": s.row_count, "sha256": s.sha256} for s in snapshots
            ],
        },
        note=note,
    )
    await session.execute(
        text("""
        INSERT INTO retention_capture(event_id,hold_id,source,row_count,sha256,payload)
        VALUES (:event,:hold,:source,:rows,:sha,:data)
    """),
        [
            {
                "event": event.id,
                "hold": hold.id,
                "source": s.source,
                "rows": s.row_count,
                "sha": s.sha256,
                "data": s.payload,
            }
            for s in snapshots
        ],
    )
