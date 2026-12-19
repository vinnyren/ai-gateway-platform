"""审计哈希链（方案 5.11）。

每行 hash = SHA-256(prev_hash || canonical_json(行内容))。追加在调用方的事务内进行，
以事务级 advisory lock 串行化，保证链顺序与提交顺序一致。表本身由数据库触发器保证 append-only。
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.models import AuditLog

GENESIS_HASH = "0" * 64
_LOCK_KEY = 0x6175646974  # "audit"


@dataclass(frozen=True, slots=True)
class Actor:
    subject: str
    realm: str
    request_id: str | None = None
    # 已验签属性，仅供附加策略评估，审计链不存身份标签、地址。
    groups: tuple[str, ...] = ()
    mfa: bool = False
    peer: str = ""


def _canonical(fields: dict[str, Any]) -> str:
    return json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )


def _row_fields(row: AuditLog) -> dict[str, Any]:
    return {
        "occurred_at": row.occurred_at.astimezone(UTC).isoformat(),
        "actor": row.actor,
        "realm": row.realm,
        "action": row.action,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "before": row.before,
        "after": row.after,
        "request_id": row.request_id,
        "note": row.note,
    }


def compute_hash(prev_hash: str, row: AuditLog) -> str:
    return hashlib.sha256((prev_hash + _canonical(_row_fields(row))).encode()).hexdigest()


async def append(
    session: AsyncSession,
    actor: Actor,
    action: str,
    resource_type: str,
    resource_id: str,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    note: str | None = None,
) -> AuditLog:
    """在当前事务内追加一条审计记录。调用方负责提交。"""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
    prev = await session.scalar(select(AuditLog.hash).order_by(AuditLog.id.desc()).limit(1))
    row = AuditLog(
        occurred_at=datetime.now(UTC),  # 微秒精度，与 timestamptz 一致，读回后可复算
        actor=actor.subject,
        realm=actor.realm,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        before=_jsonable(before),
        after=_jsonable(after),
        request_id=actor.request_id,
        note=note,
        prev_hash=prev or GENESIS_HASH,
    )
    row.hash = compute_hash(row.prev_hash, row)
    session.add(row)
    await session.flush()
    return row


def _jsonable(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """先经 JSON 往返，确保哈希计算用的值与 JSONB 读回的值一致（如 UUID、datetime 转字符串）。"""
    if value is None:
        return None
    result: dict[str, Any] = json.loads(_canonical(value))
    return result


@dataclass(frozen=True, slots=True)
class ChainReport:
    ok: bool
    checked: int
    first_bad_id: int | None
    tail_hash: str


async def verify_chain(
    session: AsyncSession,
    batch: int = 1000,
    *,
    after_id: int = 0,
    after_hash: str = GENESIS_HASH,
) -> ChainReport:
    """按 id 顺序复算链。默认从头开始；给出 after_id / after_hash（如已锚定的链尾）时
    只复算其后的部分，调用方须另行确认 after_id 那一行的哈希就是 after_hash。"""
    expected_prev = after_hash
    checked = 0
    last_id = after_id
    while True:
        rows = (
            await session.scalars(
                select(AuditLog).where(AuditLog.id > last_id).order_by(AuditLog.id).limit(batch)
            )
        ).all()
        if not rows:
            return ChainReport(True, checked, None, expected_prev)
        for row in rows:
            if row.prev_hash != expected_prev or compute_hash(row.prev_hash, row) != row.hash:
                return ChainReport(False, checked, row.id, expected_prev)
            expected_prev = row.hash
            checked += 1
            last_id = row.id
