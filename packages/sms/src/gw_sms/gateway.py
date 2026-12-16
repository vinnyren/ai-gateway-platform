"""对外入口：拦截器 → 按权重选厂商 → 失败切换到下一个厂商 → 全部失败时撤销限额计数。

sms4j 的 ``SmsFactory`` + ``SmsLoad`` + 代理拦截器合在这里；
配置用字典（来自 Helm values / 环境变量）。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import fields
from typing import Any

from gw_sms.core import SmsBlend, SmsError, SmsResponse
from gw_sms.guard import Processor, normalize_phone
from gw_sms.load import SmoothWeightedLoad
from gw_sms.providers import SUPPLIERS

log = logging.getLogger("gw_sms")

# 配置字典里的驼峰键（sms4j 的 yaml 写法）也接受
_ALIASES = {
    "configId": "config_id",
    "accessKeyId": "access_key_id",
    "accessKeySecret": "access_key_secret",
    "sdkAppId": "sdk_app_id",
    "templateId": "template_id",
    "templateName": "template_name",
    "maxRetries": "max_retries",
    "retryInterval": "retry_interval",
}


def build_blend(spec: Mapping[str, Any]) -> SmsBlend:
    """由配置字典构造一个厂商实现。必填 ``supplier``，其余键对应该厂商配置类的字段。"""
    spec = {_ALIASES.get(k, k): v for k, v in spec.items()}
    supplier = str(spec.pop("supplier", "")).strip()
    cls = SUPPLIERS.get(supplier)
    if cls is None:
        raise SmsError(
            f"不支持的短信厂商：{supplier or '（未填）'}；可选 {', '.join(sorted(SUPPLIERS))}"
        )
    names = {f.name for f in fields(cls.config_class)}
    unknown = sorted(set(spec) - names)
    if unknown:
        raise SmsError(f"{supplier} 不认识的配置项：{', '.join(unknown)}")
    if "templates" in spec:
        spec["templates"] = {str(k): str(v) for k, v in dict(spec["templates"] or {}).items()}
    return cls(cls.config_class(**spec))


class SmsGateway:
    def __init__(
        self,
        blends: Iterable[SmsBlend],
        processors: Iterable[Processor] = (),
        *,
        failover: bool = True,
    ) -> None:
        self._load: SmoothWeightedLoad[SmsBlend] = SmoothWeightedLoad()
        for blend in blends:
            self._load.add(blend)
        if not self._load.items():
            raise SmsError("没有配置短信厂商")
        self._processors = sorted(processors, key=lambda p: p.order)
        self._failover = failover

    @classmethod
    def from_config(
        cls, specs: Sequence[Mapping[str, Any]], processors: Iterable[Processor] = (), **kw: Any
    ) -> SmsGateway:
        return cls([build_blend(s) for s in specs], processors, **kw)

    def blends(self) -> list[SmsBlend]:
        return self._load.items()

    def get(self, config_id: str) -> SmsBlend:
        for blend in self._load.items():
            if blend.config_id == config_id:
                return blend
        raise SmsError(f"没有短信配置：{config_id}")

    async def send(
        self,
        phone: str,
        template: str,
        params: Mapping[str, str] | None = None,
        *,
        config_id: str | None = None,
    ) -> SmsResponse:
        return await self.mass_send([phone], template, params, config_id=config_id)

    async def mass_send(
        self,
        phones: Sequence[str],
        template: str,
        params: Mapping[str, str] | None = None,
        *,
        config_id: str | None = None,
    ) -> SmsResponse:
        """template 为业务模板名（各厂商在 ``templates`` 里换算成自己的模板 ID）。
        config_id 指定厂商时不做切换。拦截器拒发抛 SmsError；厂商失败返回 success=False。"""
        phones = [normalize_phone(p) for p in phones if p and p.strip()]
        values = dict(params or {})
        for processor in self._processors:
            await processor.pre(phones, template, values)
        tried: set[str] = set()
        response: SmsResponse | None = None
        try:
            while True:
                blend = self.get(config_id) if config_id else self._load.pick(frozenset(tried))
                if blend is None:
                    break
                tried.add(blend.config_id)
                try:
                    response = await blend.mass_send(phones, template, values)
                except SmsError as exc:
                    # 厂商配置不全（缺模板、缺字段）只影响这一家，照常切换下一家
                    log.warning("短信厂商 %s 配置错误：%s", blend.config_id, exc)
                    response = SmsResponse(
                        success=False, config_id=blend.config_id, data=str(exc), code="CONFIG"
                    )
                if response.success or config_id or not self._failover:
                    break
                log.warning(
                    "短信厂商 %s 发送失败（%s），切换下一个", blend.config_id, response.code
                )
        except BaseException:
            await self._rollback(phones)
            raise
        if response is None:
            response = SmsResponse(success=False, config_id="", data="没有可用的短信厂商")
        if not response.success:
            await self._rollback(phones)
        return response

    async def _rollback(self, phones: list[str]) -> None:
        for processor in self._processors:
            try:
                await processor.failed(phones)
            except Exception:
                log.exception("撤销短信拦截状态失败")

    async def aclose(self) -> None:
        for blend in self._load.items():
            await blend.aclose()
