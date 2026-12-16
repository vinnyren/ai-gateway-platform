"""开发与测试用的假厂商：不发真短信，只记日志并保存在内存里（白牌实例未配厂商时也用它）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import httpx

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse
from gw_sms.guard import mask_phone

log = logging.getLogger("gw_sms")


@dataclass(frozen=True, slots=True)
class SentMessage:
    phones: tuple[str, ...]
    template_id: str
    params: dict[str, str] = field(default_factory=dict)


@dataclass(kw_only=True)
class MemoryConfig(BaseConfig):
    # 置真时每次都返回失败，用于测试故障切换
    fail: bool = False


class MemorySms(SmsBlend):
    supplier = "memory"
    config_class = MemoryConfig
    config: MemoryConfig

    def __init__(self, config: BaseConfig, *, client: httpx.AsyncClient | None = None) -> None:
        super().__init__(config, client=client)
        self.sent: list[SentMessage] = []

    def _text_params(self, message: str) -> dict[str, str]:
        return {self.config.template_name or "content": message}

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        if self.config.fail:
            return self.ok("memory: 配置为失败", False, "FAIL")
        self.sent.append(SentMessage(tuple(phones), template_id, dict(params)))
        # 变量里可能是验证码，日志只记号码（脱敏）与模板
        log.info("memory 短信：%s 模板 %s", ",".join(mask_phone(p) for p in phones), template_id)
        return self.ok({"phones": len(phones)}, True, "OK")
