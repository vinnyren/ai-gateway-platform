"""追踪作用域与脱敏回放包。OTel 仅通过已核验的网关摘要关联上游尝试。"""

import base64
import hashlib
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api import approvals, audit, lens_traces
from portal_api.api.traffic_routes import _REF, _TENANT
from portal_api.lens_traces import LensSpan
from portal_api.models import Approval, ApprovalStatus


async def gateway_scopes(ch: ClickHouse, refs: list[str]) -> dict[str, str]:
    if not refs:
        return {}
    scopes = {}
    try:
        for i in range(0, len(refs), 64):
            rows = await ch.query(
                f"""
                SELECT {_REF} ref,any({_TENANT}) tenant FROM request_trace FINAL
                WHERE occurred_at>=now64(3)-toIntervalDay(14) AND kind='request'
                    AND {_REF} IN {{refs:Array(String)}}
                GROUP BY ref HAVING count()=1
            """,
                {"refs": refs[i : i + 64]},
            )
            scopes.update({r["ref"]: r["tenant"] for r in rows})
    except (ClickHouseError, httpx.HTTPError) as exc:
        raise HTTPException(503, "网关追踪核查失败，请稍后重试") from exc
    return scopes


async def register(session: AsyncSession, ch: ClickHouse, rows: list[dict[str, Any]]) -> None:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["trace_id"], []).append(row)
    scope = {}
    for key, spans in grouped.items():
        tenant = ""
        linked = ""
        for span in spans:
            t = span.pop("_tenant") or ""
            ref = span.pop("_linked") or ""
            if (
                not isinstance(t, str)
                or not isinstance(ref, str)
                or (t and not re.fullmatch("[a-f0-9]{16}", t))
                or (ref and not re.fullmatch("[a-f0-9]{32}", ref))
            ):
                raise HTTPException(422, "追踪与租户摘要格式无效")
            if (t and tenant and t != tenant) or (ref and linked and ref != linked):
                raise HTTPException(409, "单条追踪不可跨租户或网关请求")
            tenant = t or tenant
            linked = ref or linked
        if linked and (not tenant or linked == key):
            raise HTTPException(422, "请同时上报租户摘要与独立的网关追踪摘要")
        if tenant:
            for span in spans:
                value = tenant + "/" + span["session_ref"]
                span["session_ref"] = hashlib.sha256(value.encode()).hexdigest()[:16]
        # 没有可信租户关联时，一次导出只含一条独立追踪。
        scope[key] = (
            tenant or hashlib.sha256(("trace/" + key).encode()).hexdigest()[:16],
            linked or None,
        )
    refs = await gateway_scopes(ch, list({ref for _, ref in scope.values() if ref}))
    for tenant, gateway in scope.values():
        if gateway and refs.get(gateway) != tenant:
            raise HTTPException(409, "无法核实同租户网关请求，禁止跨域关联")
    if not scope:
        return
    await session.execute(
        text("""
        INSERT INTO lens_trace_scope(trace_id,tenant_ref,gateway_ref)
        VALUES(:trace,:tenant,:gateway) ON CONFLICT DO NOTHING
    """),
        [{"trace": k, "tenant": scope[k][0], "gateway": scope[k][1]} for k in sorted(scope)],
    )
    stored = await session.execute(
        text("""
        SELECT * FROM lens_trace_scope WHERE trace_id=ANY(CAST(:ids AS text[]))
    """),
        {"ids": list(scope)},
    )
    if any(scope[r.trace_id] != (r.tenant_ref, r.gateway_ref) for r in stored):
        raise HTTPException(409, "已有追踪的租户或请求归属不可更改")


class LensManifest(BaseModel):
    schema_version: Literal[1] = 1
    algorithm: Literal["AES-256-GCM"] = "AES-256-GCM"
    trace_id: str
    tenant_ref: str
    gateway_ref: str | None
    session_ref: str
    created_at: datetime
    steps: int
    failures: int
    digest: str


class ReplayPackage(BaseModel):
    manifest: LensManifest
    spans: list[LensSpan]


async def package(session: AsyncSession, ch: ClickHouse, trace_id: str) -> ReplayPackage:
    spans = await lens_traces.steps(ch, [trace_id], include_cost=True)
    if not spans:
        raise HTTPException(404, "追踪已过期")
    gateway: str | None = None
    if spans[0].source == "gateway":
        tenant = (await gateway_scopes(ch, [trace_id])).get(trace_id)
        if not tenant:
            raise HTTPException(409, "网关请求归属不唯一")
    else:
        row = (
            await session.execute(
                text("""
            SELECT * FROM lens_trace_scope WHERE trace_id=:key
        """),
                {"key": trace_id},
            )
        ).first()
        if not row:
            raise HTTPException(409, "历史导入缺少租户边界，不能打包。请重新导入授权追踪。")
        tenant = row.tenant_ref
        gateway = row.gateway_ref
        if gateway:
            if (await gateway_scopes(ch, [gateway])).get(gateway) != tenant:
                raise HTTPException(409, "关联请求已过期或租户不一致")
            related = await lens_traces.steps(ch, [gateway], include_cost=True)
            if not related or related[0].source != "gateway":
                raise HTTPException(409, "关联请求不可用")
            spans.extend(related)
    if len(spans) > 2000:
        raise HTTPException(422, "回放包上限为 2000 步，请缩小采样范围")
    spans.sort(key=lambda s: (s.start_ms, bool(s.parent_id), s.span_id))
    digest = hashlib.sha256("\n".join(s.model_dump_json() for s in spans).encode()).hexdigest()
    manifest = LensManifest(
        trace_id=trace_id,
        tenant_ref=tenant,
        gateway_ref=gateway,
        session_ref=next(s.session_ref for s in spans if s.trace_id == trace_id),
        created_at=datetime.now(UTC),
        steps=len(spans),
        failures=sum(s.failed for s in spans),
        digest=digest,
    )
    return ReplayPackage(manifest=manifest, spans=spans)


class ReplayTicket(BaseModel):
    id: uuid.UUID
    status: str
    reason: str
    expires: datetime | None
    created_at: datetime
    manifest: LensManifest


class SealedProof(BaseModel):
    file: str
    key: str


async def _snapshot(session: AsyncSession, target: str) -> dict[str, Any]:
    return {"trace_id": target, "downloaded": False}


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, LensManifest)
    if payload.trace_id != approval.target_id or not approval.checker:
        raise approvals.ApprovalError(409, "证据与申请不匹配")
    return approval.current or {}, {"digest": payload.digest, "valid_hours": 24, "downloads": 1}


async def _local(session: AsyncSession, litellm: LiteLLMAdmin, target: str) -> None:
    # 授权只在本地生效，由一次性下载记录控制，无网关配置需要投影。
    return


EXPORT = approvals.register(
    approvals.ApprovalKind(
        type="lens_export",
        target_type="lens",
        payload_model=LensManifest,
        submit_permission=("audit", "read"),
        decide_permission=("integration", "manage"),
        snapshot=_snapshot,
        apply=_apply,
        project=_local,
        department_of=lambda _: None,
    )
)


async def tickets(session: AsyncSession, trace: str, actor: audit.Actor) -> list[ReplayTicket]:
    rows = await session.execute(
        text("""
        SELECT a.*,d.approval_id IS NOT NULL AS used
        FROM approval a LEFT JOIN lens_download d ON a.id=d.approval_id
        WHERE a.type='lens_export' AND a.target_id=:trace AND a.maker=:sub
        ORDER BY a.created_at DESC LIMIT 10
    """),
        {"trace": trace, "sub": actor.subject},
    )
    result = []
    for row in rows:
        expires = row.applied_at + timedelta(hours=24) if row.applied_at else None
        status = (
            "used"
            if row.used
            else "expired"
            if expires and expires <= datetime.now(UTC)
            else row.status
        )
        manifest = LensManifest.model_validate(row.payload)
        result.append(
            ReplayTicket(
                id=row.id,
                status=status,
                reason=row.reason,
                expires=expires,
                created_at=row.created_at,
                manifest=manifest,
            )
        )
    return result


async def request_export(
    session: AsyncSession, ch: ClickHouse, trace: str, actor: audit.Actor, reason: str
) -> uuid.UUID:
    packet = await package(session, ch, trace)
    try:
        item = await approvals.submit(session, actor, EXPORT, trace, packet.manifest, reason)
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, "该追踪已有待审申请") from exc
    await session.commit()
    return item.id


async def download(
    session: AsyncSession, ch: ClickHouse, trace: str, actor: audit.Actor, key: uuid.UUID
) -> SealedProof:
    approval = await session.get(Approval, key, with_for_update=True)
    if (
        not approval
        or approval.maker != actor.subject
        or approval.type != EXPORT.type
        or approval.target_id != trace
    ):
        raise HTTPException(404, "未找到本人的导出申请")
    if (
        approval.status != ApprovalStatus.APPLIED
        or not approval.applied_at
        or approval.applied_at + timedelta(hours=24) <= datetime.now(UTC)
        or not approval.checker
        or approval.checker == approval.maker
    ):
        raise HTTPException(403, "需独立复核通过，且在生效后 24 小时内下载")
    packet = await package(session, ch, trace)
    manifest = LensManifest.model_validate(approval.payload)
    if packet.manifest.model_copy(update={"created_at": manifest.created_at}) != manifest:
        raise HTTPException(409, "证据已变化，请重新申请")
    inserted = await session.scalar(
        text("""
       INSERT INTO lens_download(approval_id) VALUES(:id)
       ON CONFLICT DO NOTHING RETURNING approval_id
    """),
        {"id": key},
    )
    if not inserted:
        raise HTTPException(409, "本次授权已使用，请重新申请")
    # 一行清单和逐行脱敏步骤，浏览器在鉴别密文后再次核对步骤清单摘要。
    data = "\n".join(
        [manifest.model_dump_json(), *(s.model_dump_json() for s in packet.spans)]
    ).encode()
    secret = AESGCM.generate_key(bit_length=256)
    tag, nonce = b"LENS1", os.urandom(12)
    sealed = tag + nonce + AESGCM(secret).encrypt(nonce, data, tag)
    await audit.append(
        session,
        actor,
        "lens.replay_export",
        "approval",
        str(key),
        after={"trace": trace, "digest": manifest.digest, "steps": manifest.steps},
        note=approval.reason,
    )
    await session.commit()
    return SealedProof(file=base64.b64encode(sealed).decode(), key=secret.hex())
