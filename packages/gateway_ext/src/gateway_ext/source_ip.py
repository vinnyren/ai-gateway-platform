"""令牌来源 IP 白名单的运行时校验（方案 5.17，替代 LiteLLM Enterprise 的 IP 白名单）。

门户把规范化后的网段写在 key metadata.allowed_cidrs；为空或缺失（老令牌）表示不限来源。
pre-call 最先执行：被拒的请求不审核、不预扣。

调用方 IP 不用 LiteLLM 的 requester_ip_address 直接判断：打开 use_x_forwarded_for 时它是整串
X-Forwarded-For（最左项调用方可伪造）。这里保持该选项关闭，requester_ip_address 即直连对端，
再按 GATEWAY_TRUSTED_PROXY_HOPS（网关前面会追加 X-Forwarded-For 的可信代理层数，经 Ingress
时为 1）从右往左数出调用方。推不出来（链比可信层数短：绕过入口直连网关）时拒绝。
"""

import asyncio
import json
import logging
import os
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from gateway_ext.billing import _reject
from gateway_ext.publisher import _shared_client
from gw_contracts.access_policy import AccessPolicy
from gw_contracts.admission import AdmissionLimits
from gw_contracts.events import ALLOWED_CIDRS_FIELD
from gw_contracts.governance import lookup
from gw_domain.network import IPAddress, allowed, client_ip

_METADATA_FIELDS = ("metadata", "litellm_metadata")


def trusted_hops() -> int:
    hops = int(os.environ.get("GATEWAY_TRUSTED_PROXY_HOPS", "0"))
    if hops < 0:
        raise ValueError("GATEWAY_TRUSTED_PROXY_HOPS 不能为负")
    return hops


def _peer(data: dict[str, Any]) -> str | None:
    """LiteLLM 写入的直连对端。

    它写进 metadata 或 litellm_metadata（按路由），并覆盖请求体里的同名值；另一个字典里的
    同名值则可能是调用方自己塞的，所以两处都有且不一致时视为无法确定。
    """
    seen = {
        str(meta["requester_ip_address"])
        for field in _METADATA_FIELDS
        if isinstance(meta := data.get(field), dict) and meta.get("requester_ip_address")
    }
    return seen.pop() if len(seen) == 1 else None


def _forwarded_for(data: dict[str, Any]) -> str | None:
    request = data.get("proxy_server_request")
    headers = request.get("headers") if isinstance(request, dict) else None
    if not isinstance(headers, Mapping):
        return None
    values = [str(v) for k, v in headers.items() if str(k).lower() == "x-forwarded-for"]
    return ", ".join(values) if values else None


def check(user_api_key_dict: Any, data: dict[str, Any], hops: int | None = None) -> None:
    meta = getattr(user_api_key_dict, "metadata", None)
    cidrs = meta.get(ALLOWED_CIDRS_FIELD) if isinstance(meta, dict) else None
    if not cidrs or not isinstance(cidrs, list):
        return
    ip = client_ip(_peer(data), _forwarded_for(data), trusted_hops() if hops is None else hops)
    if ip is None or not allowed(ip, [str(c) for c in cidrs]):
        raise _reject(403, "ip_not_allowed", "该令牌不允许从当前来源 IP 调用")


def _region_allowed(ip: IPAddress, regions: list[str]) -> bool:
    # 地址归属只使用部署方维护的网段表。忽略请求声明的地区，映射缺失时拒绝。
    try:
        table = json.loads(os.environ.get("GATEWAY_REGION_CIDRS", "{}"))
        if not isinstance(table, dict):
            return False
        matches = [
            name
            for name, networks in table.items()
            if isinstance(networks, list)
            and all(isinstance(v, str) for v in networks)
            and allowed(ip, networks)
        ]
        return len(matches) == 1 and matches[0] in regions
    except ValueError:
        return False


async def authorize(
    auth: Any, data: dict[str, Any], call_type: str, limits: AdmissionLimits
) -> None:
    meta = getattr(auth, "metadata", None)
    token = meta.get("token_id") if isinstance(meta, dict) else None
    ip = client_ip(_peer(data), _forwarded_for(data), trusted_hops()) if limits.networks else None
    region = lookup(limits.networks, str(ip)) if ip else None
    outcome = "allowed"
    try:
        check(auth, data)
        access(auth, data, call_type, region=(region or "") if limits.networks else None)
        if (
            limits.require_project
            and isinstance(meta, dict)
            and meta.get("kind") == "internal"
            and not meta.get("project_id")
        ):
            raise _reject(
                403, "attribution_required", "缺少项目归属，请由部门管理员补发限定项目的令牌"
            )
    except Exception as exc:
        outcome = getattr(exc, "type", "unavailable")
        raise
    finally:
        if token and (limits.networks or limits.require_project):
            try:
                tid = str(uuid.UUID(str(token)))
                async with asyncio.timeout(0.08):
                    now = int(time.time())
                    pipe = _shared_client().pipeline(transaction=False)
                    if (
                        limits.require_project
                        and isinstance(meta, dict)
                        and meta.get("kind") == "internal"
                    ):
                        rollup = "gw:attribution:" + datetime.now(
                            ZoneInfo("Asia/Shanghai")
                        ).strftime("%Y%m%d")
                        if outcome in ("allowed", "attribution_required"):
                            pipe.hincrby(rollup, outcome, 1)
                            pipe.expire(rollup, 86400 * 31)
                    if region:
                        k = "gw:region:" + tid
                        pipe.zadd(k, {region: now})
                        pipe.zremrangebyscore(k, 0, now - 86400)
                        pipe.expire(k, 86400)
                    # 不记录来源地址、请求内容或令牌原文，仅保留有限的决策样本。
                    pipe.lpush(
                        "gw:access:recent", json.dumps([now, tid, region or "未映射", outcome])
                    )
                    pipe.ltrim("gw:access:recent", 0, 199)
                    pipe.expire("gw:access:recent", 86400)
                    await pipe.execute()
            except Exception:
                logging.getLogger(__name__).warning("access sample unavailable")


def access(
    auth: Any,
    data: dict[str, Any],
    call_type: str,
    *,
    now: datetime | None = None,
    region: str | None = None,
) -> None:
    meta = getattr(auth, "metadata", None)
    policy = meta.get("portal_policy") if isinstance(meta, dict) else None
    if not isinstance(policy, dict) or "access" not in policy:
        return
    try:
        rules = AccessPolicy.model_validate(policy["access"])
    except ValueError as exc:
        raise _reject(503, "access_unavailable", "无法核验令牌访问策略") from exc
    if rules.denied_cidrs or rules.regions:
        ip = client_ip(_peer(data), _forwarded_for(data), trusted_hops())
        if ip is None or allowed(ip, rules.denied_cidrs):
            raise _reject(403, "ip_not_allowed", "禁止从当前来源调用")
        if rules.regions and not (
            region in rules.regions if region is not None else _region_allowed(ip, rules.regions)
        ):
            raise _reject(403, "region_not_allowed", "令牌未开放当前来源地区")
    if rules.start and rules.end:
        local = (now or datetime.now(UTC)).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
        inside = (
            rules.start <= local < rules.end
            if rules.start < rules.end
            else local >= rules.start or local < rules.end
        )
        if not inside:
            raise _reject(403, "outside_access_hours", "不在令牌开放时段内")
    if rules.endpoints:
        endpoint = {
            "acompletion": "chat",
            "pass_through_endpoint": "passthrough",
            "agenerate_content": "google_text",
            "generate_content": "google_text",
            "image_generation": "image_generation",
            "aimage_generation": "image_generation",
            "transcription": "audio_transcription",
            "atranscription": "audio_transcription",
            "completion": "chat",
            "anthropic_messages": "messages",
            "aanthropic_messages": "messages",
            "messages": "messages",
            "responses": "responses",
            "aresponses": "responses",
            "embedding": "embedding",
            "aembedding": "embedding",
            "rerank": "rerank",
            "arerank": "rerank",
            "text_completion": "text",
            "atext_completion": "text",
        }.get(call_type)
        if endpoint not in rules.endpoints:
            raise _reject(403, "endpoint_not_allowed", "令牌未开放当前接口")
