"""客户组织调用的预扣（方案 5.5、ADR-0009），在 LiteLLM pre-call 钩子里执行。

流程：按 key metadata 判断是否客户令牌 → 进程内价目快照查售价 → 估算预扣额 → Valkey 原子预扣
→ 把网关生成的预扣 id 写进请求 metadata，日志回调把它带进结算事件，worker 以它为幂等键结算。

拒绝时抛 ProxyException（PoC #1：type 与 code 原样返回给客户端，流式请求在发出任何 SSE 之前被拒）：
- 402 insufficient_quota：没有余量够的套餐桶，可用金额也不足以覆盖预扣
- 402 token_limit_exceeded：超出令牌限额（日、月或累计，组织管理员设置）
- 403 account_inactive：组织未开户、被冻结、逾期停用或尚未同步到网关
- 404 model_not_found：模型未在当前价目表上架
- 503 billing_unavailable：Valkey 不可用、价目快照缺失或结算积压超过阈值（计费熔断）。
  客户组织 fail-closed：计费系统故障时暂停服务，部门令牌不受影响

客户端能在请求里写 metadata：钩子总是先删掉客户端自带的同名字段再写入自己的值。
"""

import asyncio
import json
import logging
import os
import re
import time
import uuid
from typing import Any

import redis.asyncio as redis
from litellm.proxy._types import ProxyException

from gateway_ext import harness
from gateway_ext.metrics import BILLING_CIRCUIT_OPEN, PRICE_SNAPSHOT_VERSION, RESERVE
from gateway_ext.publisher import _shared_client
from gw_contracts.billing_state import BillingState, HoldRequest, ReserveResult, billing_lag
from gw_contracts.bundles import BUNDLE_KEY, BundleConfig
from gw_contracts.customer_management import attribution
from gw_contracts.events import CUSTOMER_ORG_FIELD, USAGE_STREAM, Reservation
from gw_contracts.price_snapshot import PriceSnapshot, current_version, load
from gw_domain.billing import reserve_amount, snapshot_rule
from gw_domain.plans import from_ms
from gw_domain.points import PointPolicy

logger = logging.getLogger("gateway_ext.billing")

BILLING_FIELD = "gw_billing"
_METADATA_FIELDS = ("metadata", "litellm_metadata")


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


class Reserver:
    def __init__(
        self,
        client: "redis.Redis | None" = None,
        *,
        hold_timeout_s: int | None = None,
        default_max_output_tokens: int | None = None,
        max_lag: int | None = None,
        refresh_s: float = 5.0,
        require_publication: bool = False,
        stream: str = USAGE_STREAM,
        group: str | None = None,
    ) -> None:
        self._client = client
        self._state: BillingState | None = None
        # 预扣到期时间：回调超过它仍未到达时由 worker 兜底（方案 5.5 异常兜底）
        self.hold_timeout_s = hold_timeout_s or _env_int("GATEWAY_HOLD_TIMEOUT_S", 600)
        self.default_max_output_tokens = default_max_output_tokens or _env_int(
            "GATEWAY_DEFAULT_MAX_OUTPUT_TOKENS", 8192
        )
        # 计费熔断：结算消费组未读事件超过此数即拒绝新的客户组织请求
        self.max_lag = max_lag or _env_int("GATEWAY_BILLING_MAX_LAG", 100_000)
        self.require_publication = require_publication
        self.refresh_s = refresh_s
        self.stream = stream
        self.group = group or os.environ.get("GATEWAY_BILLING_GROUP", "portal_worker")
        self._snapshot: PriceSnapshot | None = None
        self._snapshot_checked = 0.0
        self._bundles: dict[str, BundleConfig] = {}
        self._lag_ok = True
        self._lag_checked = 0.0

    def _valkey(self) -> "redis.Redis":
        if self._client is None:
            self._client = _shared_client()
        return self._client

    def _billing(self) -> BillingState:
        if self._state is None:
            self._state = BillingState(self._valkey())
        return self._state

    async def _price_snapshot(self) -> PriceSnapshot | None:
        """进程内缓存的售价快照；每 refresh_s 秒看一次 current 版本号，变了才重新加载。"""
        now = time.monotonic()
        if self._snapshot is None or now - self._snapshot_checked >= self.refresh_s:
            version = await current_version(self._valkey())
            if version is not None and (
                self._snapshot is None or self._snapshot.version != version
            ):
                self._snapshot = await load(self._valkey(), version) or self._snapshot
                if self._snapshot is not None:
                    PRICE_SNAPSHOT_VERSION.set(self._snapshot.version)
            catalog = await self._valkey().get(BUNDLE_KEY)
            self._bundles = {
                k: BundleConfig.model_validate(v) for k, v in json.loads(catalog or "{}").items()
            }
            self._snapshot_checked = now
        return self._snapshot

    async def _backlog_ok(self) -> bool:
        now = time.monotonic()
        if now - self._lag_checked >= self.refresh_s:
            lag = await billing_lag(self._valkey(), self.stream, self.group)
            self._lag_ok = lag is None or lag <= self.max_lag
            BILLING_CIRCUIT_OPEN.set(0 if self._lag_ok else 1)
            if not self._lag_ok:
                logger.error("billing circuit open: %s lag %s > %s", self.stream, lag, self.max_lag)
            self._lag_checked = now
        return self._lag_ok

    async def reserve(
        self, user_api_key_dict: Any, data: dict[str, Any], *, input_only: bool = False
    ) -> None:
        """客户组织令牌预扣，部门令牌只记录版本。预扣失败时抛 ProxyException。"""
        try:
            outcome = await self._reserve(user_api_key_dict, data, input_only=input_only)
        except ProxyException as exc:
            RESERVE.labels(str(exc.type)).inc()
            raise
        if outcome is not None:
            RESERVE.labels(outcome).inc()

    async def _reserve(
        self, user_api_key_dict: Any, data: dict[str, Any], *, input_only: bool
    ) -> str | None:
        """返回放行结果（ok / plan）；不是客户组织令牌时返回 None。"""
        for field in _METADATA_FIELDS:
            metadata = data.get(field)
            if isinstance(metadata, dict):
                metadata.pop(BILLING_FIELD, None)
        key_meta = getattr(user_api_key_dict, "metadata", None) or {}
        if key_meta.get("kind") == "internal" and key_meta.get("department_id"):
            try:
                # 内部调用价目只用于冻结版本。限制读取时间，避免缓存故障拖慢部门请求。
                async with asyncio.timeout(0.25):
                    snapshot = await self._price_snapshot()
            except Exception:
                logger.warning(
                    "department price snapshot unavailable; use event time", exc_info=True
                )
                return None
            if snapshot is not None:
                _stash(data, {"price_version": snapshot.effective().version})
            return None
        if key_meta.get("kind") != "customer":
            return None
        org_id = str(key_meta.get(CUSTOMER_ORG_FIELD) or "")
        token_id = str(key_meta.get("token_id") or "")
        if not org_id or not token_id:
            raise _reject(403, "account_inactive", "令牌未绑定客户组织")
        team_meta = getattr(user_api_key_dict, "team_metadata", None) or {}
        tier = str(team_meta.get("price_tier") or "standard")
        model = str(data.get("model") or "")

        try:
            if self.require_publication:
                from gateway_ext.publication import published

                rule_access = (await published(self._valkey())).get(model)
                if not rule_access or not rule_access.allows(model, org_id):
                    raise _reject(404, "model_not_found", "该模型尚未对当前组织上架")
            if not await self._backlog_ok():
                raise _reject(503, "billing_unavailable", "计费系统繁忙，请稍后重试")
            snapshot = await self._price_snapshot()
        except ProxyException:
            raise
        except Exception as exc:
            logger.exception("billing state unavailable")
            raise _reject(503, "billing_unavailable", "计费系统暂不可用") from exc
        if snapshot is None:
            raise _reject(503, "billing_unavailable", "价目表尚未发布")
        created_ms = time.time_ns() // 1_000_000
        snapshot = snapshot.effective(org_id, created_ms)
        rule = snapshot_rule(snapshot.sell, model, tier, org_id)
        if rule is None:
            raise _reject(404, "model_not_found", f"模型 {model} 未上架")

        prompt_bytes, max_output = _prompt_bytes(data), 0 if input_only else self._max_output(data)
        amount: int = reserve_amount(rule, prompt_bytes, max_output)
        bundle = self._bundles.get(model)
        if bundle:
            from gateway_ext import bundles

            bundles.check(bundle, model, org_id, data)
            if not rule.per_request:
                raise _reject(503, "bundle_price", "组合缺少按次价，请联系运营核对")
            amount = rule.per_request
            # 预留整合答复将引入的候选文本。按次计价不受额外 token 数影响。
            prompt_bytes += 128 + len(bundle.members) * 16384
        hold_id = uuid.uuid4().hex
        # 仅使用网关鉴权后的令牌配置。请求 metadata 或上游透传的标签不参与预算。
        policy = key_meta.get("portal_policy") or {}
        raw_tags = policy.get("tags", []) if isinstance(policy, dict) else None
        if (
            not isinstance(raw_tags, list)
            or len(raw_tags) > 20
            or any(
                not isinstance(x, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", x)
                for x in raw_tags
            )
        ):
            raise _reject(403, "invalid_billing_tags", "请联系管理员核对令牌计费标签")
        labels = set(raw_tags)
        # 仅从受信门户元数据派生，按组织、环境、分组分别取限额。
        environment = policy.get("environment")
        group = policy.get("group_name")
        if environment in ("test", "prod"):
            labels.add("env." + str(environment))
        if isinstance(group, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", group):
            labels.add("app." + group)
        tags = harness.labelled(tuple(sorted(labels)))
        point_units = PointPolicy.parse(snapshot.sell.get("points", {})).reserve_units(
            amount, model, tier, from_ms(created_ms)
        )
        request = HoldRequest(
            point_units=point_units,
            billing_tags=tags,
            hold_id=hold_id,
            org_id=org_id,
            call_id=str(data.get("litellm_call_id") or ""),
            token_id=token_id,
            member_id=str(key_meta.get("member_id") or ""),
            attributed=attribution.get() is not None,
            price_version=snapshot.version,
            tier=tier,
            amount_micros=amount,
            timeout_s=self.hold_timeout_s,
            model=model,
            est_tokens=prompt_bytes + max_output,
        )
        try:
            result, budget_team_id = await self._billing().reserve_with_team(
                request, now_ms=created_ms
            )
            # 普通预扣无额外查询。套餐必须保留已选中的桶及时间窗，迟到回调不得改扣现金。
            plan = (
                await self._billing().hold(hold_id)
                if result in (ReserveResult.PLAN, ReserveResult.POINTS)
                else None
            )
            if result is ReserveResult.POINTS and (not plan or plan.point_holds is None):
                raise RuntimeError("point reservation missing")
            if result is ReserveResult.PLAN and not (
                plan and plan.plan_bucket_id and plan.plan_field
            ):
                raise RuntimeError("plan reservation missing")
        except Exception as exc:
            logger.exception("reserve failed org=%s", org_id)
            raise _reject(503, "billing_unavailable", "计费系统暂不可用") from exc
        if result is ReserveResult.PLAN_BUSY:
            raise _reject(429, "plan_concurrency", "已达套餐并发上限，请稍后重试")
        if result is ReserveResult.PLAN_RATE:
            raise _reject(429, "plan_rate", "已达套餐每分钟请求上限")
        if result is ReserveResult.POINT_FROZEN:
            raise _reject(403, "point_frozen", "点点账户已冻结，请联系财务核对")
        if result is ReserveResult.POINT_BUDGET:
            raise _reject(402, "point_budget_exceeded", "组织、团队、成员或标签的点点预算不足")
        if result is ReserveResult.POINT_LIMIT:
            raise _reject(402, "point_limit", "套餐与可用点点不足，未扣现金")
        if result is ReserveResult.INSUFFICIENT:
            raise _reject(402, "insufficient_quota", "余额不足")
        if result is ReserveResult.PRODUCT_DENIED:
            raise _reject(403, "product_not_allowed", "该模型或组合产品不在当前成员的授权范围内")
        if result is ReserveResult.CUSTOMER_BUDGET:
            raise _reject(402, "customer_budget_exceeded", "组织、团队、成员或标签的可用预算不足")
        if result is ReserveResult.CUSTOMER_RATE:
            raise _reject(
                429, "customer_rate_exceeded", "已达到组织、团队、成员或标签的每分钟速率限制"
            )
        if result is ReserveResult.UNATTRIBUTED:
            raise _reject(403, "customer_unattributed", "客户归因信息缺失，已隔离")
        if result is ReserveResult.TOKEN_LIMIT:
            raise _reject(402, "token_limit_exceeded", "已达令牌的消费限额")
        if result in (ReserveResult.INACTIVE, ReserveResult.NO_ACCOUNT):
            raise _reject(403, "account_inactive", "客户组织未开通或已停用")
        if result not in (ReserveResult.OK, ReserveResult.PLAN, ReserveResult.POINTS):
            raise _reject(503, "billing_unavailable", "预扣失败，请重试")
        evidence = None
        if bundle:
            try:
                evidence = await bundles.prepare(bundle, user_api_key_dict, data)
                await self._billing().attach_bundle(hold_id, evidence)
            except (Exception, asyncio.CancelledError):
                await self._billing().release(org_id, hold_id)
                raise
        reservation = Reservation(
            budget_team_id=budget_team_id,
            bundle=evidence,
            billing_tags=tags,
            tier=tier,
            created_ms=created_ms,
            plan_bucket_id=plan.plan_bucket_id if plan else None,
            plan_field=plan.plan_field if plan else None,
            point_holds=plan.point_holds if plan else None,
            addon_first=bool(plan and plan.addon_first),
        )
        _stash(
            data,
            {
                "hold_id": hold_id,
                "price_version": snapshot.version,
                "reservation": reservation.model_dump(exclude_none=True, exclude_defaults=True),
            },
        )
        return result.value.lower()

    async def release_unused(self, kwargs: dict[str, Any]) -> None:
        """调用结束却没有任何用量（上游报错、被拒）：不会有结算事件，直接释放预扣。

        在日志回调里执行，失败只记日志：预扣到期后 worker 会兜底释放。
        """
        payload = kwargs.get("standard_logging_object")
        metadata = payload.get("metadata") if isinstance(payload, dict) else None
        key_meta = (metadata or {}).get("user_api_key_auth_metadata") or {}
        hold_id = billing_stash(kwargs).get("hold_id")
        org_id = key_meta.get(CUSTOMER_ORG_FIELD)
        if key_meta.get("kind") != "customer" or not hold_id or not org_id:
            return
        try:
            await self._billing().release(str(org_id), str(hold_id))
        except Exception:
            logger.exception("failed to release hold %s; the worker will release it later", hold_id)

    def _max_output(self, data: dict[str, Any]) -> int:
        for name in ("max_completion_tokens", "max_tokens", "max_output_tokens"):
            value = data.get(name)
            if isinstance(value, int) and value > 0:
                break
        else:
            value = self.default_max_output_tokens
        count = data.get("n")
        return value * (count if type(count) is int and count > 0 else 1)


def _prompt_bytes(data: dict[str, Any]) -> int:
    """输入上界：请求正文（messages / input / prompt 等）序列化后的 UTF-8 字节数。"""
    from gateway_ext.media_meter import units

    if count := units(data):
        return count
    body = {
        k: data[k]
        for k in (
            "messages",
            "input",
            "prompt",
            "system",
            "tools",
            "functions",
            "response_format",
            "query",
            "documents",
            "instruction",
            "instructions",
        )
        if k in data
    }
    return len(json.dumps(body, ensure_ascii=False, default=str).encode())


def _reject(code: int, kind: str, message: str) -> ProxyException:
    return ProxyException(message=message, type=kind, param=None, code=code)


def _stash(data: dict[str, Any], stash: dict[str, Any]) -> None:
    data.setdefault("metadata", {})[BILLING_FIELD] = stash
    if isinstance(data.get("litellm_metadata"), dict):
        data["litellm_metadata"][BILLING_FIELD] = stash


def billing_stash(kwargs: dict[str, Any]) -> dict[str, Any]:
    """日志回调里取回 pre-call 写入的预扣信息；没有则为空。"""
    metadata = (kwargs.get("litellm_params") or {}).get("metadata") or {}
    stash = metadata.get(BILLING_FIELD)
    return stash if isinstance(stash, dict) else {}
