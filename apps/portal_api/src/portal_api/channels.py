"""渠道管理与投影（方案 5.16、cleanroom/channels.md、ADR-0018）。

门户是渠道的唯一来源；LiteLLM 里的部署是投影，model_info.id = 渠道名，随时可从门户状态重放：
- 启用的渠道 → 部署：模型名、上游、凭证、权重、优先级、按合规等级写死的 access group，
  以及当前价目表里该渠道的成本价（LiteLLM 只用它计部门原生预算的花费）
- 停用、归档的渠道 → 删除部署

投影期间持渠道行锁：同一渠道的投影（接口改动、价目表发布、定时同步）串行，后到者读到的是最新状态。
写库与投影分两步：写库提交后才投影，投影失败只记 projection_error，不回滚门户状态，
由 project-channels 任务重试。
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ContentArchiveError, KeyRing
from gw_contracts.litellm_admin import Deployment, LiteLLMAdmin, LiteLLMAdminError
from gw_domain.catalog import (
    ChannelRuleError,
    ComplianceLevel,
    Provider,
    access_group,
    check_protocol,
    litellm_cost_fields,
    litellm_model,
)
from gw_domain.price_book import PriceBook
from gw_domain.pricing import PriceRule
from portal_api import supplier
from portal_api.models import Channel, ChannelStatus, PlatformSetting
from portal_api.price_book import latest
from portal_api.release_models import ProviderConnection, ReleaseBinding
from portal_api.settings import Settings

COMPLIANCE_FIELD = "gw_compliance_level"
HEALTH_PREFIX = "channel_health_"


class HealthPolicy(BaseModel, frozen=True, extra="forbid"):
    window_minutes: int = Field(default=15, ge=1, le=1440, strict=True)
    min_calls: int = Field(default=10, ge=1, le=1000000, strict=True)
    error_percent: int = Field(default=20, ge=1, le=100, strict=True)


async def health_policy(session: AsyncSession) -> HealthPolicy:
    names = [HEALTH_PREFIX + key for key in HealthPolicy.model_fields]
    rows = await session.scalars(select(PlatformSetting).where(PlatformSetting.name.in_(names)))
    return HealthPolicy.model_validate({r.name.removeprefix(HEALTH_PREFIX): r.value for r in rows})


class ChannelError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class SecretBox:
    """渠道凭证的加解密。主密钥环与内容留存、实名分开（第三把密钥）；附加数据绑定渠道 id，
    密文不能挪到别的渠道下解开。"""

    def __init__(self, ring: KeyRing) -> None:
        self._ring = ring

    @classmethod
    def from_settings(cls, settings: Settings) -> "SecretBox | None":
        from portal_api.channel_kms import load_ring

        ring = load_ring(settings)
        return cls(ring) if ring else None

    def seal(self, channel_id: uuid.UUID, secret: str) -> tuple[str, bytes]:
        return self._ring.wrap(secret.encode(), f"channel/{channel_id}")

    def open(self, channel: Channel | ProviderConnection) -> str | None:
        if channel.secret_kek is None or channel.secret_sealed is None:
            return None
        try:
            return self._ring.unwrap(
                channel.secret_kek, channel.secret_sealed, f"channel/{channel.id}"
            ).decode()
        except (ContentArchiveError, InvalidTag) as exc:
            # 主密钥轮换后缺了旧密钥、或密钥不对：记为该渠道的投影错误，不影响其他渠道
            raise ChannelError(503, f"channel secret cannot be decrypted: {exc!r}") from exc


def check_deployable_url(url: str | None) -> None:
    host = (urlsplit(url or "").hostname or "").rstrip(".").lower()
    if host == "invalid" or host.endswith(".invalid"):
        raise ChannelError(422, "演示占位地址不能下发到真实网关，请配置可用上游")


def check_base_url(url: str | None, level: ComplianceLevel, *, prod: bool) -> None:
    """生产环境的外部渠道只能走 https；内部实验渠道指向集群内服务（CLIProxyAPI），允许 http。"""
    if url is None:
        return
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise ChannelError(422, "上游地址格式错误") from exc
    if parts.query or parts.fragment or any(c.isspace() for c in url):
        raise ChannelError(422, "上游地址不能包含空白、查询参数或片段")
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ChannelError(422, "base_url must be an absolute http(s) URL")
    if parts.username or parts.password:
        raise ChannelError(422, "base_url must not carry credentials")
    if parts.scheme == "http" and prod and level is not ComplianceLevel.INTERNAL_EXPERIMENT:
        raise ChannelError(422, "base_url must use https")


async def validate_route(session: AsyncSession, channel: Channel) -> None:
    """同名部署共享调用协议和向量维度。按模型名串行，覆盖并发创建首条渠道的情况。"""
    if channel.status is ChannelStatus.ARCHIVED:
        return
    check_protocol(
        channel.model_kind,
        channel.provider,
        channel.base_url,
        channel.dimensions,
        channel.max_documents,
    )
    with session.no_autoflush:
        await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(channel.model))))
        peer = await session.scalar(
            select(Channel.id)
            .where(
                Channel.model == channel.model,
                Channel.id != channel.id,
                Channel.status != ChannelStatus.ARCHIVED,
                (Channel.model_kind != channel.model_kind)
                | Channel.dimensions.is_distinct_from(channel.dimensions),
            )
            .limit(1)
        )
    if peer is not None:
        raise ChannelRuleError("同一对外模型名的非归档渠道必须使用相同的模型类型和向量维度")


def state(channel: Channel) -> dict[str, Any]:
    """审计与接口用的快照：不含任何凭证材料。"""
    return {
        "name": channel.name,
        "model": channel.model,
        "model_kind": channel.model_kind.value,
        "rpm": channel.rpm,
        "tpm": channel.tpm,
        "timeout_seconds": channel.timeout_seconds,
        "max_retries": channel.max_retries,
        "context_tokens": channel.context_tokens,
        "dimensions": channel.dimensions,
        "max_documents": channel.max_documents,
        "compliance_level": channel.compliance_level.value,
        "provider": channel.provider.value,
        "upstream_model": channel.upstream_model,
        "base_url": channel.base_url,
        "has_secret": channel.secret_sealed is not None,
        "secret_version": channel.secret_version or 0,
        "secret_expires_at": channel.secret_expires_at.isoformat()
        if channel.secret_expires_at
        else None,
        "weight": channel.weight,
        "priority": channel.priority,
        "status": channel.status.value,
    }


def desired_deployment(channel: Channel, secret: str | None, cost: PriceRule | None) -> Deployment:
    params: dict[str, Any] = {
        "model": litellm_model(channel.provider, channel.upstream_model),
        "weight": channel.weight,
        # LiteLLM 的 order 从 1 起、小者优先；门户 priority 从 0 起
        "order": channel.priority + 1,
    }
    for key, value in {
        "rpm": channel.rpm,
        "tpm": channel.tpm,
        "timeout": channel.timeout_seconds,
        "max_retries": channel.max_retries,
    }.items():
        if value is not None:
            params[key] = value
    # 自托管向量别名不含 text-embedding-3。已校验的固定维度必须传至兼容上游。
    if (
        channel.provider == Provider.OPENAI_COMPATIBLE
        and channel.model_kind.mode == "embedding"
        and channel.dimensions
    ):
        params["allowed_openai_params"] = ["dimensions"]
    if secret is not None:
        params["api_key"] = secret
    if channel.base_url is not None:
        params["api_base"] = channel.base_url
    if cost is not None:
        params.update(litellm_cost_fields(cost))
    return Deployment(
        model_id=channel.name,
        model_name=channel.model,
        litellm_params=params,
        model_info={
            # 按合规等级写死（ADR-0018），没有任何输入能改变它
            "access_groups": [access_group(channel.compliance_level)],
            COMPLIANCE_FIELD: channel.compliance_level.value,
            "mode": channel.model_kind.mode,
            "gw_model_kind": channel.model_kind.value,
            # 供网关成本选路使用。LiteLLM 的原生 token 单价不含按次采购费。
            **({"gw_request_cost_micros": cost.per_request} if cost and cost.per_request else {}),
            # 不传空值。清除旧值时投影器删除重建，避免 /model/update 的合并语义。
            **{
                key: limit
                for key, limit in {
                    "gw_context_tokens": channel.context_tokens,
                    "gw_dimensions": channel.dimensions,
                    "gw_max_documents": channel.max_documents,
                }.items()
                if limit is not None
            },
        },
    )


async def current_book(session: AsyncSession) -> PriceBook | None:
    row = await latest(session)
    return PriceBook.parse(row.content) if row is not None else None


async def release_deployment(
    session: AsyncSession, channel: Channel, binding: ReleaseBinding, desired: Deployment
) -> None:
    connection = await session.get(ProviderConnection, binding.connection_id)
    assert connection
    candidate = (
        litellm_model(channel.provider, binding.candidate)
        if binding.stage in ("group", "canary") and binding.candidate
        else ""
    )
    desired.model_info["gw_release"] = {
        "stage": binding.stage,
        "revision": binding.revision,
        "connection_revision": connection.revision,
        "candidate": candidate,
        "test_group": binding.test_group or "",
        "percent": binding.percent,
    }


async def readback(admin: LiteLLMAdmin, desired: Deployment, binding: ReleaseBinding) -> None:
    remote = await admin.deployment(desired.model_id) or {}
    info = remote.get("model_info") or {}
    params = remote.get("litellm_params") or {}
    if not isinstance(info, dict) or not isinstance(params, dict):
        raise ChannelError(502, "网关回读格式异常，请重新同步或回退")
    release = info.get("gw_release")
    version = release.get("revision") if isinstance(release, dict) else None
    mismatch = [k for k, value in desired.payload()["model_info"].items() if info.get(k) != value]
    mismatch += [
        k
        for k, value in desired.litellm_params.items()
        if k != "api_key" and params.get(k) != value
    ]
    if remote.get("model_name") != desired.model_name:
        mismatch.append("model_name")
    binding.observed = {"revision": version if type(version) is int else None, "mismatch": mismatch}
    binding.read_at = datetime.now(UTC)
    if mismatch:
        raise ChannelError(502, "网关回读不一致（" + "、".join(mismatch) + "），请重试或回退")


async def project(
    sessionmaker: async_sessionmaker[AsyncSession],
    admin: LiteLLMAdmin,
    box: SecretBox | None,
    channel_id: uuid.UUID,
    *,
    verify_only: bool = False,
    withdraw_only: bool = False,
) -> str | None:
    """把一个渠道投影到 LiteLLM。返回错误说明，成功时为 None。"""
    async with sessionmaker() as session, session.begin():
        channel = await session.get(
            Channel, channel_id, with_for_update=True, populate_existing=True
        )
        if channel is None:
            return "channel not found"
        # The employee transport never exposes its credential or a callable deployment to LiteLLM.
        if channel.personal_connection_id is not None:
            if withdraw_only:
                return None
            if (
                channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT
                or channel.secret_sealed
            ):
                channel.projection_error = "个人连接必须仅限内部且使用共享凭证"
                return channel.projection_error
            channel.projected_at = datetime.now(UTC)
            channel.projection_error = None
            return None
        try:
            guard = (
                await session.execute(
                    text("""
                SELECT guard_reason,contract_end FROM supply_monitor WHERE channel_id=:key
                AND (state IN ('open','held') OR contract_end<=now())
            """),
                    {"key": channel_id},
                )
            ).first()
            control = await supplier.load(session, channel_id)
            blocked = await supplier.block_reason(session, channel, control)
            # 抽检任务只允许摘除。锁内复核，不能因并发复核或改版误发健康渠道。
            if withdraw_only and (channel.status != ChannelStatus.ACTIVE or not (guard or blocked)):
                return None
            binding = await session.get(ReleaseBinding, channel_id)
            if binding:
                binding.observed = binding.read_at = None
            if channel.status is ChannelStatus.ACTIVE and (guard or blocked):
                if not verify_only:
                    await admin.delete_deployment(channel.name)
                if await admin.deployment(channel.name) is not None:
                    raise ChannelError(502, "渠道摘除未通过回读，请重试")
                reason = (guard.guard_reason or "折扣合同已到期") if guard else blocked
                channel.projection_error = f"渠道已摘除，{reason}。请在渠道预案中核查"[:1000]
                return None if withdraw_only else channel.projection_error
            if channel.status is ChannelStatus.ACTIVE:
                if channel.secret_expires_at and channel.secret_expires_at <= datetime.now(UTC):
                    if not verify_only:
                        await admin.delete_deployment(channel.name)
                    raise ChannelError(409, "渠道凭据已到期，需轮换后重新投影")
                if channel.secret_sealed is not None and box is None:
                    raise ChannelError(503, "channel KEK is not configured")
                secret = box.open(channel) if box is not None else None
                book = await current_book(session)
                cost = book.cost_rule(channel.name) if book is not None else None
                desired = desired_deployment(channel, secret, cost)
                supplier.apply(channel, control, desired)
                if binding:
                    await release_deployment(session, channel, binding, desired)
                if not verify_only:
                    await admin.ensure_deployment(desired)
                if binding:
                    await readback(admin, desired, binding)
            elif verify_only:
                if await admin.deployment(channel.name) is not None:
                    raise ChannelError(502, "已停用的渠道在网关中仍然存在")
            else:
                await admin.delete_deployment(channel.name)
        except LiteLLMAdminError as exc:
            # LiteLLM 校验错误可能回显整个部署（含密钥）。不保存、回传上游响应体。
            reason = f"HTTP {exc.status}" if exc.status else "连接失败"
            channel.projection_error = f"LiteLLM 渠道同步失败（{reason}），请检查配置与网关日志"
            return channel.projection_error
        except (ValueError, TypeError, AttributeError):
            channel.projection_error = "LiteLLM 回读响应格式错误，请重试或回退"
            return channel.projection_error
        except ChannelError as exc:
            channel.projection_error = str(exc)[:1000]
            return channel.projection_error
        if not verify_only:
            channel.projected_at = datetime.now(UTC)
        channel.projection_error = None
        return None


async def project_all(
    sessionmaker: async_sessionmaker[AsyncSession],
    admin: LiteLLMAdmin,
    box: SecretBox | None,
) -> dict[str, str]:
    """重放全部渠道。返回 {渠道名: 错误}；空表示全部成功。"""
    async with sessionmaker() as session:
        rows = (await session.execute(select(Channel.id, Channel.name))).all()
    errors: dict[str, str] = {}
    for channel_id, name in rows:
        error = await project(sessionmaker, admin, box, channel_id)
        if error is not None:
            errors[name] = error
    return errors


@dataclass(frozen=True, slots=True)
class Health:
    status: Literal["idle", "insufficient", "healthy", "degraded"]
    calls: int
    failed: int
    window_minutes: int
    min_calls: int
    source: Literal["attempts", "metered"]


async def health(
    ch: ClickHouse, name: str, now: datetime | None = None, *, policy: HealthPolicy | None = None
) -> Health:
    """优先使用渠道尝试。历史计量样本单独标注，两个口径不能混加。"""
    policy = policy or HealthPolicy()
    now = (now or datetime.now(UTC)).astimezone(UTC)
    params = {
        "name": name,
        "since": (now - timedelta(minutes=policy.window_minutes)).strftime("%Y-%m-%d %H:%M:%S.%f")[
            :-3
        ],
        "until": now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
    }
    window = (
        " WHERE channel_id = {name:String}"
        " AND occurred_at >= {since:DateTime64(3, 'UTC')}"
        " AND occurred_at <= {until:DateTime64(3, 'UTC')}"
    )
    count = "SELECT count() AS calls, countIf(NOT succeeded) AS failed FROM "
    rows = await ch.query(
        count
        + "request_trace FINAL"
        + window
        + " AND kind = 'attempt' AND error_code NOT IN ('content_filter','client_disconnected')",
        params,
    )
    attempts = bool(rows and int(rows[0]["calls"]))
    if not attempts:
        rows = await ch.query(count + "usage_event FINAL" + window, params)
    calls = int(rows[0]["calls"]) if rows else 0
    failed = int(rows[0]["failed"]) if rows else 0
    status: Literal["idle", "insufficient", "degraded", "healthy"]
    if not calls:
        status = "idle"
    elif calls < policy.min_calls:
        status = "insufficient"
    elif failed * 100 >= policy.error_percent * calls:
        status = "degraded"
    else:
        status = "healthy"
    return Health(
        status,
        calls,
        failed,
        policy.window_minutes,
        policy.min_calls,
        "attempts" if attempts else "metered",
    )


def provider_of(value: str) -> Provider:
    return Provider(value)
