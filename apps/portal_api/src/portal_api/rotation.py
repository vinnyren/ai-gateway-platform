"""双钥切换。网关旧钥必须回读到明确到期时间，门户才交付新凭据。"""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import audit
from portal_api.gateway_resources import remote_call
from portal_api.models import ApiToken, TokenStatus
from portal_api.projection import key_metadata


@dataclass(frozen=True)
class Rotation:
    source: uuid.UUID
    metadata: str
    expiry: datetime | None
    fuse: int | None
    seconds: int
    limits: dict[str, int]


async def prepare(
    admin: LiteLLMAdmin, old: ApiToken, hours: int, fuse: int | None, minutes: int = 0
) -> Rotation:
    if (
        old.status != TokenStatus.ACTIVE
        or not old.litellm_key_hash
        or (
            old.expires_at
            and old.expires_at <= datetime.now(UTC) + timedelta(hours=hours, minutes=minutes + 1)
        )
    ):
        raise HTTPException(409, "原令牌须在宽限期结束后仍有有效期")
    if any(
        (
            old.limit_daily_micros,
            old.limit_monthly_micros,
            old.limit_total_micros,
            old.portal_policy.get("pending"),
            old.portal_policy.get("until"),
        )
    ):
        raise HTTPException(
            409, "此令牌有独立消费上限或待核对额度。为避免重置用量，不允许并行换发。"
        )
    data = await remote_call(
        admin, "GET", "/key/list", params={"return_full_object": "true", "key_alias": str(old.id)}
    )
    item = next(
        (
            r
            for r in data.get("keys", [])
            if r.get("token") == old.litellm_key_hash and r.get("key_alias") == str(old.id)
        ),
        None,
    )
    if not item or item.get("metadata") != key_metadata(old) or item.get("models") != old.models:
        raise HTTPException(409, "令牌投影不匹配，请先核对配置")
    if any(
        item.get(k)
        for k in (
            "blocked",
            "aliases",
            "model_max_budget",
            "budget_limits",
            "model_rpm_limit",
            "model_tpm_limit",
            "permissions",
            "guardrails",
            "allowed_routes",
            "allowed_passthrough_routes",
            "object_permission_id",
            "policies",
            "allowed_cache_controls",
        )
    ):
        raise HTTPException(409, "存在暂停、别名或无法安全复制的网关权限，不能并行换发")
    if item.get("max_budget") is not None and (
        not old.customer_org_id
        or not fuse
        or item.get("budget_duration") != "1d"
        or item["max_budget"] != fuse / 1_000_000
    ):
        raise HTTPException(409, "独立预算不能跨令牌合并，禁止并行换发")
    limits = {
        k: int(item[k])
        for k in ("rpm_limit", "tpm_limit", "max_parallel_requests")
        if item.get(k) is not None
    }
    return Rotation(
        old.id,
        json.dumps(key_metadata(old), sort_keys=True),
        old.expires_at,
        fuse,
        hours * 3600 + minutes * 60,
        limits,
    )


async def cutoff(admin: LiteLLMAdmin, old: ApiToken, plan: Rotation) -> datetime:
    if (
        await prepare(admin, old, plan.seconds // 3600, plan.fuse, (plan.seconds % 3600) // 60)
        != plan
    ):
        raise HTTPException(409, "轮换期间原令牌已被修改，请重新核对")
    now = datetime.now(UTC)
    if old.expires_at and old.expires_at <= now + timedelta(seconds=plan.seconds + 30):
        raise HTTPException(409, "原令牌剩余有效期不足")
    if plan.seconds == 0:
        assert old.litellm_key_hash
        try:
            await admin.delete_keys([old.litellm_key_hash])
            if await admin.find_key_hash(str(old.id)) is not None:
                raise HTTPException(502, "网关仍能读到旧令牌，请立即核查并手动吊销")
        except LiteLLMAdminError as exc:
            raise HTTPException(502, "无法确认吊销，请核对原令牌状态") from exc
        old.status = TokenStatus.REVOKED
        old.revoked_at = now
        return now
    await remote_call(
        admin,
        "POST",
        "/key/update",
        json={"key": old.litellm_key_hash, "duration": f"{plan.seconds}s"},
    )
    data = await remote_call(
        admin, "GET", "/key/list", params={"return_full_object": "true", "key_alias": str(old.id)}
    )
    raw = next(
        (
            r.get("expires")
            for r in data.get("keys", [])
            if r.get("token") == old.litellm_key_hash and r.get("key_alias") == str(old.id)
        ),
        None,
    )
    try:
        end = datetime.fromisoformat(str(raw))
    except ValueError:
        end = now
    if not end.tzinfo or abs((end - now).total_seconds() - plan.seconds) > 25:
        raise HTTPException(502, "网关未确认旧钥到期时间，请核对旧钥状态")
    return end


async def retire(sessionmaker: async_sessionmaker[AsyncSession], admin: LiteLLMAdmin) -> int:
    failures = 0
    async with sessionmaker() as session:
        ids = list(
            await session.scalars(
                select(ApiToken.id).where(
                    ApiToken.id.in_(
                        select(ApiToken.previous_id).where(ApiToken.previous_id.is_not(None))
                    ),
                    ApiToken.expires_at <= datetime.now(UTC),
                    ApiToken.status == TokenStatus.ACTIVE,
                )
            )
        )
    for uid in ids:
        try:
            async with sessionmaker() as session, session.begin():
                old = await session.get(ApiToken, uid, with_for_update=True)
                if old and old.status == TokenStatus.ACTIVE and old.litellm_key_hash:
                    await admin.delete_keys([old.litellm_key_hash])
                    old.status = TokenStatus.REVOKED
                    old.revoked_at = datetime.now(UTC)
                    await audit.append(
                        session,
                        audit.Actor("system:rotation", "system"),
                        "token.rotation_retired",
                        "api_token",
                        str(uid),
                    )
        except LiteLLMAdminError:
            failures += 1
    return failures
