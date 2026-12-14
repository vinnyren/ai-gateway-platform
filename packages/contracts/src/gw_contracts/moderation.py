"""内容安全的跨进程契约（方案 5.12）：审核接口、关键词表在 Valkey 中的位置、违规事件。

- ContentModerator：网关调用的审核接口。已签约云厂商的实现待选定厂商并取得凭证后接入
  （PoC 报告 #10）；KeywordModerator 读运营维护的关键词表，开发、测试、演练与生产补充都用它。
- 关键词表由 portal_worker 从门户库同步到 Valkey `gw:moderation:terms`（JSON 数组）。
- 违规事件经 Valkey Stream `moderation_events` 发往 portal_worker 落库，门户据此计数与冻结。
  事件不含违规正文：正文随内容留存加密保存，复核走调阅审批（方案 5.13）。
"""

import json
import logging
import time
from datetime import datetime
from enum import StrEnum
from typing import Protocol

import redis.asyncio as redis
from pydantic import BaseModel, ConfigDict, Field

from gw_domain.moderation import KeywordRules, Term

logger = logging.getLogger("gw_contracts.moderation")

TERMS_KEY = "gw:moderation:terms"
MODERATION_STREAM = "moderation_events"


class Stage(StrEnum):
    INPUT = "input"
    OUTPUT = "output"


class ModerationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    blocked: bool
    labels: tuple[str, ...] = ()
    provider: str = ""


PASS = ModerationResult(blocked=False)


class ModerationUnavailable(RuntimeError):
    """审核服务不可用（超时、鉴权失败、厂商故障）。网关按 fail-open 配置决定放行还是拒绝。"""


class ContentModerator(Protocol):
    async def moderate(self, text: str, stage: Stage) -> ModerationResult: ...


class KeywordModerator:
    """按 Valkey 中的关键词表审核；表每 refresh_s 秒重读一次，读失败时沿用上一份。"""

    provider = "keyword"

    def __init__(self, client: "redis.Redis", refresh_s: float = 30.0) -> None:
        self._client = client
        self.refresh_s = refresh_s
        self._rules: KeywordRules | None = None
        self._loaded = 0.0

    async def _current(self) -> KeywordRules:
        now = time.monotonic()
        if self._rules is None or now - self._loaded >= self.refresh_s:
            try:
                self._rules = KeywordRules(await load_terms(self._client))
            except Exception as exc:
                if self._rules is None:
                    raise ModerationUnavailable(f"keyword list unavailable: {exc}") from exc
                logger.warning("keeping the previous keyword list: %s", exc)
            self._loaded = now
        return self._rules

    async def moderate(self, text: str, stage: Stage) -> ModerationResult:
        labels = (await self._current()).match(text)
        return ModerationResult(blocked=bool(labels), labels=labels, provider=self.provider)


async def load_terms(client: "redis.Redis") -> list[Term]:
    raw = await client.get(TERMS_KEY)
    if raw is None:
        return []
    return [Term(str(item["term"]), str(item["label"])) for item in json.loads(raw)]


async def publish_terms(client: "redis.Redis", terms: list[Term]) -> None:
    payload = json.dumps(
        [{"term": t.term, "label": t.label} for t in terms], ensure_ascii=False, sort_keys=True
    )
    await client.set(TERMS_KEY, payload)


class ModerationEvent(BaseModel):
    """一次命中：输入被拒或输出被截断。只记客户组织调用（部门调用不做实时审核）。"""

    model_config = ConfigDict(frozen=True)

    schema_version: int = 1
    event_id: str = Field(min_length=1, description="网关生成，落库幂等键")
    call_id: str
    customer_org_id: str = Field(min_length=1)
    token_id: str
    model: str
    stage: Stage
    labels: tuple[str, ...]
    provider: str
    occurred_at: datetime
