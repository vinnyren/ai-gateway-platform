"""渠道双轨、供应商快照与准入。采集地址由平台复核或由部署管理员维护。"""

import asyncio
import json
import ssl
from copy import deepcopy
from datetime import UTC, datetime, time, timedelta
from typing import Any, Self
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import Deployment
from gw_domain.catalog import ComplianceLevel
from gw_domain.plans import BILLING_TZ
from portal_api import audit, price_book, service_endpoints
from portal_api.models import Channel, ChannelStatus
from portal_api.probes import service
from portal_api.release_models import ReleaseBinding
from portal_api.settings import Settings, match_hosted


def plan_bases(settings: Settings) -> set[str]:
    return {
        u.rstrip("/")
        for u in settings.subscription_bases
        if u.startswith("https://") and not service_endpoints.personal_path(u)
    }


async def check_track(
    session: AsyncSession,
    level: str,
    base: str | None,
    secret: str | None,
    settings: Settings,
    *,
    personal: bool = False,
) -> None:
    endpoint = (base or "").rstrip("/")
    if endpoint:
        await service_endpoints.require_scope(session, endpoint, personal=personal)
    plans = plan_bases(settings)
    split = urlsplit(endpoint)
    classified = endpoint in plans
    if personal and classified:
        raise HTTPException(409, "企业订阅与个人套餐必须使用独立地址")
    plan_secret = bool(secret and secret.startswith("sk-sp-"))
    if level == ComplianceLevel.DOMESTIC_SUBSCRIPTION and not classified:
        raise HTTPException(422, "套餐端点未登记，将走按量计费。请选择已登记的套餐地址")
    if level == ComplianceLevel.OFFICIAL and (classified or plan_secret):
        raise HTTPException(422, "按量渠道不可配置套餐端点或套餐凭证")
    if (
        classified
        and split.hostname == "coding.dashscope.aliyuncs.com"
        and secret
        and not plan_secret
    ):
        raise HTTPException(422, "该套餐端点需要对应的套餐凭证")
    if plan_secret and not classified and level != ComplianceLevel.INTERNAL_EXPERIMENT:
        raise HTTPException(422, "套餐凭证与按量地址不匹配")


class SupplierPolicy(BaseModel, extra="forbid"):
    daily_micros: int | None = Field(default=None, gt=0, le=10**15)
    auto_propose: bool = False
    quote_minutes: int = Field(default=1440, ge=1, le=10080)
    provider_scope: bool = False
    reserve: int = Field(default=10, ge=1, le=95)
    queue_limit: int = Field(default=10, ge=1, le=10**7)
    adaptive: bool = False
    share: int = Field(default=100, ge=1, le=100)
    borrow: bool = False


class SupplierSample(BaseModel, extra="forbid"):
    balance_micros: int | None = Field(default=None, ge=0, le=10**15)
    allowance: int | None = Field(default=None, gt=0, le=10**15)
    remaining: int | None = Field(default=None, ge=0, le=10**15)
    queued: int | None = Field(default=None, ge=0, le=10**7)
    concurrent: int | None = Field(default=None, ge=0, le=10**7)
    input_micros: int | None = Field(default=None, ge=0, le=10**15)
    output_micros: int | None = Field(default=None, ge=0, le=10**15)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if (self.input_micros is None) != (self.output_micros is None):
            raise ValueError("请同时提供输入和输出报价")
        if (self.allowance is None) != (self.remaining is None) or (
            self.allowance is not None and (self.remaining or 0) > self.allowance
        ):
            raise ValueError("请检查总次数与剩余次数")
        if not self.model_dump(exclude_none=True):
            raise ValueError("没有可用的采集指标")
        return self


class Adjustment(BaseModel):
    quality: float | None = None
    spend: int = 0
    missing: int = 0
    factor: int = 100
    reasons: list[str] = Field(default_factory=list)


class SupplierControl(BaseModel):
    revision: int = 0
    gated: bool = False
    admitted: dict[str, Any] | None = None
    policy: SupplierPolicy = Field(default_factory=SupplierPolicy)
    sample: SupplierSample | None = None
    synchronized_at: datetime | None = None
    error: str | None = None
    adjustment: Adjustment = Field(default_factory=Adjustment)
    suggestion: dict[str, int] | None = None
    approval_id: UUID | None = None


async def load(session: AsyncSession, key: UUID) -> SupplierControl:
    row = (
        (
            await session.execute(
                text("SELECT * FROM channel_control WHERE channel_id=:key"), {"key": key}
            )
        )
        .mappings()
        .first()
    )
    return SupplierControl.model_validate(row or {})


async def store(session: AsyncSession, key: UUID, data: SupplierControl) -> None:
    data.revision += 1
    args = data.model_dump()
    for field in ("policy", "sample", "admitted", "adjustment", "suggestion"):
        if args[field] is not None:
            args[field] = json.dumps(args[field], ensure_ascii=False)
    await session.execute(
        text("""
        INSERT INTO channel_control(channel_id,revision,gated,admitted,policy,sample,
            synchronized_at,error,adjustment,suggestion,approval_id)
        VALUES (:key,:revision,:gated,CAST(:admitted AS jsonb),CAST(:policy AS jsonb),
            CAST(:sample AS jsonb),:synchronized_at,:error,CAST(:adjustment AS jsonb),
            CAST(:suggestion AS jsonb),:approval_id)
        ON CONFLICT(channel_id) DO UPDATE SET revision=excluded.revision,gated=excluded.gated,
            admitted=excluded.admitted,policy=excluded.policy,sample=excluded.sample,
            synchronized_at=excluded.synchronized_at,error=excluded.error,
            adjustment=excluded.adjustment,suggestion=excluded.suggestion,
            approval_id=excluded.approval_id
    """),
        {"key": key, **args},
    )


def identity(c: Channel) -> dict[str, Any]:
    return {
        "version": c.upstream_model,
        "credential": c.secret_version,
        "endpoint": c.base_url,
        "kind": c.model_kind.value,
        "dimension": c.dimensions,
        "documents": c.max_documents,
    }


async def admission_reason(
    session: AsyncSession, c: Channel, *, approval: bool, require_real: bool = False
) -> str | None:
    at = datetime.now(UTC)
    binding = await session.get(ReleaseBinding, c.id)
    if not c.secret_sealed or (c.secret_expires_at and c.secret_expires_at <= at):
        return "请先配置有效凭证"
    native = (
        not binding
        and c.model_kind.mode == "chat"
        and (
            not c.base_url
            or c.provider.value not in ("openai", "openai_compatible", "hosted_vllm", "deepseek")
        )
    )
    if native:
        current = await price_book.latest(session)
        content: dict[str, Any] = current.content if current else {}
        if c.model not in content.get("models", {}):
            return "原生对话渠道需先发布对应模型价目"
    elif (
        not binding
        or not binding.trial
        or not binding.trial.get("ok")
        or (require_real and binding.trial.get("simulated") is not False)
        or (binding.candidate != c.upstream_model and approval)
    ):
        return "请先绑定连接并对当前上游版本执行受控试跑"
    if approval and not native:
        assert binding and binding.trial
        current = await price_book.latest(session)
        if not current or current.version != binding.price_version:
            return "试跑价目已失效，请重新试跑"
        if datetime.fromisoformat(binding.trial["checked_at"]) < at - timedelta(days=7):
            return "试跑已过期"
    if c.model_kind.mode == "chat":
        board = await service.board(session, c, at.astimezone(BILLING_TZ))
        if board.admission != "eligible":
            return "需有效正式基线、全量抽检达标且无待复核任务"
    return None


async def variant(
    session: AsyncSession,
    c: Channel,
    binding: ReleaseBinding,
    version: str,
    source: str | None = None,
) -> dict[str, Any] | None:
    """仅复用同一受控连接、模型及契约已独立放行的版本。不得再转授证明。"""
    rows = await session.scalars(
        select(Channel)
        .join(ReleaseBinding, ReleaseBinding.channel_id == Channel.id)
        .where(
            Channel.id != c.id,
            Channel.model == c.model,
            Channel.provider == c.provider,
            Channel.status == ChannelStatus.ACTIVE,
            Channel.upstream_model == version,
            Channel.compliance_level == c.compliance_level,
            ReleaseBinding.contract == binding.contract,
            ReleaseBinding.connection_id == binding.connection_id,
        )
        .order_by(Channel.name)
    )
    for other in rows:
        if source and source != str(other.id):
            continue
        control = await load(session, other.id)
        proof = control.admitted
        if (
            not control.gated
            or not proof
            or proof.get("source")
            or proof["actor"] == c.created_by
            or proof["identity"] != identity(other)
            or not control.adjustment.factor
            or (other.secret_expires_at and other.secret_expires_at <= datetime.now(UTC))
        ):
            continue
        if await session.scalar(
            text("""
            SELECT 1 FROM supply_monitor WHERE channel_id=:key
            AND (state IN ('open','held') OR contract_end<=now())
        """),
            {"key": other.id},
        ):
            continue
        if other.model_kind.mode == "chat":
            board = await service.board(session, other, datetime.now(BILLING_TZ))
            if (
                board.admission != "eligible"
                or not board.profile
                or proof["profile"] != board.profile.id
            ):
                continue
        return {
            "source": str(other.id),
            "actor": proof["actor"],
            "profile": proof["profile"],
            "at": proof["at"],
            "identity": identity(c) | {"version": version},
        }
    return None


async def block_reason(session: AsyncSession, c: Channel, data: SupplierControl) -> str | None:
    if data.gated:
        if not data.admitted or data.admitted.get("identity") != identity(c):
            return "该版本待独立准入复核"
        binding = await session.get(ReleaseBinding, c.id)
        if (
            binding
            and binding.stage in ("group", "canary")
            and (not binding.candidate or not await variant(session, c, binding, binding.candidate))
        ):
            return "候选版本准入已失效，请回退"
        if source := data.admitted.get("source"):
            proof = (
                await variant(session, c, binding, c.upstream_model, source) if binding else None
            )
            if not proof or proof["profile"] != data.admitted["profile"]:
                return "受控连接上的版本证明失效，请重新准入"
        elif c.model_kind.mode == "chat":
            state = await service.board(session, c, datetime.now(BILLING_TZ))
            if (
                state.admission != "eligible"
                or not state.profile
                or (data.admitted.get("profile") != state.profile.id)
            ):
                return "正式验真已失效或待复核"
    if data.adjustment.factor == 0:
        return "额度已耗尽或成本不完整"
    return None


def apply(c: Channel, data: SupplierControl, desired: Deployment) -> None:
    factor = data.adjustment.factor
    if 0 < factor < 100:
        desired.litellm_params["weight"] = max(1, c.weight * factor // 100)
        if c.rpm:
            desired.litellm_params["rpm"] = max(1, c.rpm * factor // 100)


def adjust(p: SupplierPolicy, s: SupplierSample | None, spend: int, missing: int) -> Adjustment:
    reasons = []
    blocked = False
    if p.daily_micros:
        if missing:
            reasons.append("成本缺失")
            blocked = True
        if spend * 100 >= p.daily_micros * (100 - p.reserve):
            reasons.append("日预算紧张")
            blocked = blocked or spend >= p.daily_micros
    if s:
        if s.queued is not None and s.queued >= p.queue_limit:
            reasons.append("排队超限")
        if s.remaining is not None and s.allowance and s.remaining * 100 <= s.allowance * p.reserve:
            reasons.append("套餐余量不足")
            blocked = blocked or not s.remaining
        if s.balance_micros == 0:
            reasons.append("上游余额耗尽")
            blocked = True
        elif (
            s.balance_micros
            and p.daily_micros
            and s.balance_micros * 100 <= p.daily_micros * p.reserve
        ):
            reasons.append("余额低于日预算保留线")
    factor = 100
    if p.adaptive:
        factor = 100 if p.borrow and not reasons else p.share
        if reasons:
            factor = max(1, factor // 2)
        if blocked:
            factor = 0
    elif p.daily_micros and (spend >= p.daily_micros or missing):
        factor = 0
    return Adjustment(spend=spend, missing=missing, factor=factor, reasons=reasons)


async def fetch(
    url: str,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    ca: str = "",
    model: str = "",
    pin: bool = False,
) -> SupplierSample:
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username is not None
        or target.fragment
    ):
        raise ValueError("采集源须使用受控 HTTPS 服务")
    uri, headers, extensions = await service_endpoints.request_url(url, pin=pin)
    async with (
        asyncio.timeout(4),
        httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=3,
            verify=ssl.create_default_context(cafile=ca) if ca else True,
        ) as client,
        client.stream("GET", uri, headers=headers, extensions=extensions) as response,
    ):
        response.raise_for_status()
        metrics = response.headers.get("content-type", "").split(";")[0] in {
            "text/plain",
            "application/openmetrics-text",
        }
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > (2 * 1024 * 1024 if metrics else 16384):
                raise ValueError("采集响应过大")
        if metrics and not data.lstrip().startswith(b"{"):
            return capacity(data.decode(), model)
        return SupplierSample.model_validate_json(data)


def capacity(data: str, model: str) -> SupplierSample:
    """只对同一服务、同一模型的各副本求和，不把缺测计成零。"""
    from prometheus_client.parser import text_string_to_metric_families

    names = {
        "vllm:num_requests_running": "concurrent",
        "vllm:num_requests_waiting": "queued",
        "llamacpp:requests_processing": "concurrent",
        "llamacpp:requests_deferred": "queued",
        "sglang:num_running_reqs": "concurrent",
        "sglang:num_queue_reqs": "queued",
    }
    seen = set()
    values: dict[str, int] = {}
    source = set()
    for family in text_string_to_metric_families(data):
        for sample in family.samples:
            key = names.get(sample.name)
            if key is None:
                continue
            label = (
                sample.labels.get("model_name")
                or sample.labels.get("served_model_name")
                or sample.labels.get("model")
            )
            if label and model and label != model:
                continue
            identity = (sample.name, tuple(sorted(sample.labels.items())))
            if (
                identity in seen
                or not 0 <= sample.value <= 10**7
                or int(sample.value) != sample.value
            ):
                raise ValueError("并发与排队指标重复或无效")
            source.add((sample.name.split(":")[0], label))
            seen.add(identity)
            values[key] = values.get(key, 0) + int(sample.value)
    if len(source) != 1:
        raise ValueError("未找到唯一模型的容量数据")
    return SupplierSample.model_validate(values)


def hosted_port(settings: Settings, channel: Channel) -> int | None:
    """Only an attested local deployment has a trusted loopback metrics endpoint."""
    local = match_hosted(settings.hosted(), channel.base_url, channel.upstream_model)
    if not local or channel.personal_connection_id:
        return None
    target = urlsplit(local.base_url)
    if target.hostname != "host.docker.internal" or target.path != "/v1":
        return None
    return target.port


async def local_capacity(port: int, model: str, secret: str | None) -> SupplierSample:
    if not secret:
        raise ValueError("请先登记自托管渠道的连接")
    async with (
        httpx.AsyncClient(timeout=4, trust_env=False) as client,
        client.stream(
            "GET",
            f"http://127.0.0.1:{port}/metrics",
            headers={"Authorization": "Bearer " + secret},
        ) as response,
    ):
        response.raise_for_status()
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            raw.extend(chunk)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError("指标响应过大")
    return capacity(raw.decode(), model)


async def sync(
    session: AsyncSession,
    c: Channel,
    data: SupplierControl,
    settings: Settings,
    sample: SupplierSample | None = None,
) -> None:
    from portal_api.supply_guard import order

    now = datetime.now(UTC)
    day = datetime.combine(now.astimezone(BILLING_TZ).date(), time(), BILLING_TZ)
    names = [c.name]
    if data.policy.provider_scope:
        names = list(
            await session.scalars(
                select(Channel.name).where(
                    Channel.provider == c.provider, Channel.compliance_level == c.compliance_level
                )
            )
        )
    args = {"names": names, "day": day, "at": now}
    spent, missing = (
        await session.execute(
            text("""
        SELECT coalesce(sum(cost_micros),0),count(*) FILTER (WHERE cost_micros IS NULL)
        FROM usage_record WHERE channel_id=ANY(CAST(:names AS text[]))
            AND occurred_at>=:day AND occurred_at<=:at
    """),
            args,
        )
    ).one()
    approved = await service_endpoints.bound(session, c.id, "supplier")
    url = approved or (settings.supplier_sources.get(c.name) if settings.env == "prod" else None)
    data.error = None
    if url:
        sample = None
        try:
            sample = await fetch(
                url, ca=settings.adapter_ca_file, model=c.upstream_model, pin=bool(approved)
            )
        except (ValueError, OSError, httpx.HTTPError):
            data.error = "采集失败，保留上次快照。请检查受控适配器。"
    elif port := hosted_port(settings, c):
        from portal_api.channels import ChannelError, SecretBox

        sample = None
        try:
            box = SecretBox.from_settings(settings)
            sample = await local_capacity(port, c.upstream_model, box.open(c) if box else None)
        except (ValueError, OSError, httpx.HTTPError, ChannelError):
            data.error = "本机采集失败，保留上次快照。请检查已绑定的凭据和推理服务指标。"
    if sample:
        data.sample = sample
        data.error = None
        data.synchronized_at = now
    previous = data.adjustment
    data.adjustment = adjust(data.policy, data.sample, int(spent), int(missing))
    if c.model_kind.mode == "chat":
        board = await service.board(session, c, now.astimezone(BILLING_TZ))
        if board.profile and not board.profile.sandbox:
            recent = next(
                (
                    e.measurement
                    for e in board.history
                    if e.kind == "run" and e.profile_id == board.profile.id and e.scope == "full"
                ),
                None,
            )
            if recent and recent.verdict != "inconclusive":
                scores = [b.score for b in recent.banks if b.score is not None]
                if scores:
                    data.adjustment.quality = round(sum(scores) / len(scores), 2)
                if recent.verdict == "warning":
                    data.adjustment.reasons.append("正式抽检低于校准线")
                    if data.policy.adaptive:
                        data.adjustment.factor = min(
                            data.adjustment.factor, max(1, data.policy.share // 2)
                        )
    if data.adjustment.reasons and (
        data.adjustment.reasons != previous.reasons or data.adjustment.factor != previous.factor
    ):
        await order(
            session,
            c.id,
            "上游余量与容量",
            "P1" if not data.adjustment.factor else "P2",
            "、".join(data.adjustment.reasons),
            f"metrics:{data.revision + 1}",
        )
    data.suggestion = None
    if (
        data.sample
        and data.sample.input_micros is not None
        and data.sample.output_micros is not None
    ):
        row = await price_book.latest(session)
        content: dict[str, Any] = row.content if row else {}
        if row and c.model in content.get("models", {}):
            old = content.get("channels", {}).get(c.name, {}).get("cost", {})
            quote = {"input": data.sample.input_micros, "output": data.sample.output_micros}
            if old.get("currency", "CNY") != "CNY" or old.get("per_request") or old.get("tiers"):
                data.error = "当前成本为外币、按次或阶梯价，请在价目表对照处理"
            elif any(old.get(k) != v for k, v in quote.items()):
                data.suggestion = {"version": row.version, **quote}
    if data.approval_id:
        pending = await session.scalar(
            text("""
            SELECT payload FROM approval WHERE id=:key AND status='pending'
        """),
            {"key": data.approval_id},
        )
        if pending:
            old = pending["content"]["channels"][c.name]["cost"]
            if not matches(data.sample, old):
                data.error = "待审报价基线已过期，请撤回旧提案后重新同步"
            data.suggestion = None
    await store(session, c.id, data)


def matches(sample: SupplierSample | None, cost: dict[str, Any]) -> bool:
    return bool(
        sample
        and sample.input_micros == cost.get("input")
        and sample.output_micros == cost.get("output")
    )


def fresh_quote(policy: SupplierPolicy, acquired: datetime | None, now: datetime) -> bool:
    return bool(
        acquired
        and acquired.tzinfo
        and timedelta(0) <= now - acquired < timedelta(minutes=policy.quote_minutes)
    )


async def verify_quote(session: AsyncSession, approval_id: UUID, content: dict[str, Any]) -> None:
    from portal_api.approvals import ApprovalError

    row = (
        await session.execute(
            text("""
        SELECT c.name,k.sample,k.error,k.policy,k.synchronized_at
        FROM channel_control k JOIN channel c ON c.id=k.channel_id
        WHERE k.approval_id=:approval FOR UPDATE OF k
    """),
            {"approval": approval_id},
        )
    ).first()
    if row and (
        row.error
        or not row.sample
        or not fresh_quote(
            SupplierPolicy.model_validate(row.policy), row.synchronized_at, datetime.now(UTC)
        )
        or not matches(
            SupplierSample.model_validate(row.sample), content["channels"][row.name]["cost"]
        )
    ):
        raise ApprovalError(409, "上游报价已变化或采集异常，请驳回旧提案后重新同步并检查有效期")


async def submit(
    session: AsyncSession, c: Channel, data: SupplierControl, actor: audit.Actor, note: str
) -> UUID:
    from portal_api import approvals

    current = await price_book.latest(session)
    quote = data.suggestion
    if not fresh_quote(data.policy, data.synchronized_at, datetime.now(UTC)):
        raise HTTPException(409, "报价超出有效期，请重新同步")
    if not quote or not current or current.version != quote["version"] or data.error:
        raise HTTPException(409, "报价已失效或价目有变化，请重新同步")
    content: dict[str, Any] = deepcopy(current.content)
    costs = content.setdefault("channels", {})
    old = costs.get(c.name, {}).get("cost", {})
    costs[c.name] = {
        "model": c.model,
        "cost": {**old, "currency": "CNY", "input": quote["input"], "output": quote["output"]},
    }
    try:
        payload = approvals.parse_payload(price_book.PRICE_BOOK_PUBLISH, {"content": content})
        approval = await approvals.submit(
            session, actor, price_book.PRICE_BOOK_PUBLISH, price_book.TARGET_ID, payload, note
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    data.approval_id = approval.id
    data.suggestion = None
    await store(session, c.id, data)
    return approval.id


async def propose_if_changed(
    session: AsyncSession, c: Channel, data: SupplierControl, actor: audit.Actor
) -> None:
    """审批按原价目版本创建。拒绝/撤回后，相同报价不得由定时巡检反复提交。"""
    if not data.policy.auto_propose or not data.suggestion or data.error:
        return
    if data.approval_id:
        prior = await session.scalar(
            text("SELECT payload FROM approval WHERE id=:id"), {"id": data.approval_id}
        )
        if prior and matches(data.sample, prior["content"]["channels"][c.name]["cost"]):
            return
    try:
        async with session.begin_nested():
            await submit(session, c, data, actor, "上游报价变动 · " + c.name)
    except HTTPException as exc:
        # 审批冲突不能撤销已生效的额度预警和降权。
        data.error = f"未自动送审，请复核待审提案及价目版本（{exc.status_code}）"
        await store(session, c.id, data)


async def scheduled(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    async with sessions() as session:
        keys = list(
            await session.scalars(
                text("""
            SELECT c.id FROM channel c LEFT JOIN channel_control k ON k.channel_id=c.id
            WHERE c.personal_connection_id IS NULL AND (k.channel_id IS NOT NULL
              OR c.name=ANY(CAST(:sources AS text[]))
              OR EXISTS (SELECT 1 FROM service_endpoint e WHERE e.channel_id=c.id
                AND e.state='active' AND e.kind='supplier'))
        """),
                {"sources": list(settings.supplier_sources)},
            )
        )
    for key in keys:
        async with sessions.begin() as s:
            channel = await s.get(Channel, key, with_for_update=True)
            if channel and channel.status == ChannelStatus.ACTIVE:
                data = await load(s, key)
                await sync(s, channel, data, settings)
                await propose_if_changed(s, channel, data, audit.Actor("system:supplier", "system"))
