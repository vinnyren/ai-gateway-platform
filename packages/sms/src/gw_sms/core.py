# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-api SmsBlend / SmsResponse, sms4j-comm SmsBlendException,
# sms4j-provider BaseConfig / AbstractSmsBlend. Modified: rewritten in Python (asyncio + httpx).
"""短信网关核心抽象：厂商配置、发送结果、厂商实现的基类（含重试）。

与 sms4j 的差别：
- 全异步；异步发送与延时发送交给调用方的任务队列，不在库里起线程池。
- 重试在基类里做（sms4j 每个厂商各写一遍），失败一律返回 ``SmsResponse(success=False)``，
  参数错误等调用方问题抛 ``SmsError``。
- 签名一律对实际发出的请求体计算（sms4j 部分厂商签名与发送分两次序列化）。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx

log = logging.getLogger("gw_sms")


class SmsError(Exception):
    """调用方错误或被拦截（参数不合法、黑名单、超出发送限额、厂商配置不全）。"""


class SmsRateLimited(SmsError):
    """超出单号码发送限额：暂时拒发，retry_after 秒后可再试。"""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class SmsResponse:
    success: bool
    config_id: str
    # 厂商原始应答（JSON 解析后）或失败说明
    data: Any = None
    # 厂商应答里的业务码（便于记录与排查）
    code: str | None = None


@dataclass(kw_only=True)
class BaseConfig:
    """各厂商共用的配置。字段名对应 sms4j BaseConfig（驼峰改为下划线）。"""

    # 配置标识；为空时取厂商名。负载均衡、限额与记录都按它区分
    config_id: str = ""
    access_key_id: str = ""
    access_key_secret: str = field(default="", repr=False)
    sdk_app_id: str = ""
    # 短信签名（国内短信须先在厂商处报备）
    signature: str = ""
    # 默认模板（send_text 用）；按模板发送时可另传
    template_id: str = ""
    # send_text 把正文放进哪个模板变量
    template_name: str = ""
    # 业务模板名 → 本厂商的模板 ID（同一业务模板在各厂商报备的 ID 不同，负载均衡时按此换算）
    templates: dict[str, str] = field(default_factory=dict)
    # 负载均衡权重
    weight: int = 1
    # 失败重试：次数与间隔（秒）
    max_retries: int = 0
    retry_interval: float = 5.0
    # 一次群发的号码数上限
    maximum: int = 1000
    # HTTP 超时（秒）
    timeout: float = 10.0

    def __post_init__(self) -> None:
        if self.weight < 1:
            raise SmsError("weight 必须 ≥ 1")
        if self.max_retries < 0:
            raise SmsError("max_retries 不能小于 0")
        if self.retry_interval <= 0:
            raise SmsError("retry_interval 必须大于 0")
        if self.timeout <= 0:
            raise SmsError("timeout 必须大于 0")
        if self.maximum < 1:
            raise SmsError("maximum 必须 ≥ 1")


class SmsBlend(ABC):
    """一个厂商账号的发送实现。子类只实现 ``_send``：把号码、模板、变量变成一次 HTTP 调用。"""

    supplier: ClassVar[str]
    config_class: ClassVar[type[BaseConfig]] = BaseConfig

    def __init__(self, config: BaseConfig, *, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._client = client
        self._own_client = client is None

    @property
    def config_id(self) -> str:
        return self.config.config_id or self.supplier

    @property
    def weight(self) -> int:
        return self.config.weight

    # ---- 对外接口 ----

    async def send(
        self, phone: str, template_id: str | None = None, params: Mapping[str, str] | None = None
    ) -> SmsResponse:
        """按模板发一条。template_id 可以是业务模板名（经 ``templates`` 换算）或厂商模板 ID，
        为空用默认模板；params 的顺序即模板变量顺序（腾讯云、华为云按位置取值）。"""
        return await self.mass_send([phone], template_id, params)

    async def send_text(self, phone: str, message: str) -> SmsResponse:
        """用默认模板发一条，正文放进 ``template_name`` 指定的变量。

        对应 sms4j ``sendMessage(phone, message)``。"""
        return await self.send(phone, None, self._text_params(message))

    async def mass_send(
        self,
        phones: Sequence[str],
        template_id: str | None = None,
        params: Mapping[str, str] | None = None,
    ) -> SmsResponse:
        phones = [p.strip() for p in phones if p and p.strip()]
        if not phones:
            raise SmsError("没有接收号码")
        if len(phones) > self.config.maximum:
            raise SmsError(f"单次群发 {len(phones)} 个号码，超过上限 {self.config.maximum}")
        template = (
            self.config.templates.get(template_id, template_id)
            if template_id
            else self.config.template_id
        )
        if not template:
            raise SmsError("没有指定模板")
        values = dict(params or {})
        attempt = 0
        while True:
            try:
                response = await self._send(phones, template, values)
            except (httpx.HTTPError, ValueError) as exc:
                # ValueError：厂商返回了无法解析的应答
                response = self.error(f"{type(exc).__name__}: {exc}")
            if response.success or attempt >= self.config.max_retries:
                return response
            attempt += 1
            log.warning("短信发送失败，第 %d 次重试（%s）", attempt, self.config_id)
            await asyncio.sleep(self.config.retry_interval)

    async def aclose(self) -> None:
        if self._client is not None and self._own_client:
            await self._client.aclose()
            self._client = None

    # ---- 子类实现 ----

    @abstractmethod
    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        """发一次请求并解析应答；网络错误直接抛 httpx 异常，由基类转成失败与重试。"""

    def _text_params(self, message: str) -> dict[str, str]:
        if not self.config.template_name:
            raise SmsError(f"{self.config_id} 没有配置 template_name，不能直接发正文")
        return {self.config.template_name: message}

    # ---- 子类可用的工具 ----

    @property
    def http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.config.timeout)
        return self._client

    def ok(self, data: Any, success: bool, code: object = None) -> SmsResponse:
        return SmsResponse(
            success=success,
            config_id=self.config_id,
            data=data,
            code=None if code is None else str(code),
        )

    def error(self, message: str) -> SmsResponse:
        return SmsResponse(success=False, config_id=self.config_id, data=message)

    def require(self, **values: str) -> None:
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise SmsError(f"{self.config_id} 缺少配置：{', '.join(missing)}")

    # 时间与随机数单独成方法，测试里可固定
    def now(self) -> datetime:
        return datetime.now(UTC)

    def nonce(self) -> str:
        return str(uuid.uuid4())


def add_cn_prefix(phone: str) -> str:
    """没有国家码的号码补 +86（sms4j ``SmsUtils.addCodePrefixIfNot``）。"""
    return phone if phone.startswith("+") else f"+86{phone}"
