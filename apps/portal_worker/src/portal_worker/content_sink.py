"""调用内容 → 加密 → 对象存储（方案 5.13、ADR-0004、ADR-0016）。

每条内容用所属主体当日的数据密钥（DEK）加密后写入 ``主体/日期/call_id``。写入以对象键为准，
重复投递只是覆盖同一对象，因此幂等。确认后立即从 Valkey 删除消息，明文不在队列中久留；
无法解析的消息进死信流时只记消息 id 与错误，不保留正文。

DEK 已销毁（该日内容已过留存期被加密销毁）时，迟到的内容直接丢弃，不会为过期日期生成新密钥。
"""

import asyncio
import logging
import time
from collections import OrderedDict
from datetime import date
from typing import Any

import redis.asyncio as redis
from pydantic import ValidationError

from gw_contracts.content_archive import (
    ContentKeyStore,
    ObjectStore,
    content_day,
    record_key,
    seal,
)
from gw_contracts.events import CONTENT_STREAM, ContentRecord
from portal_worker.stream_sink import StreamSink

logger = logging.getLogger("portal_worker.content_sink")

_CacheKey = tuple[str, str, date]


class ContentSink(StreamSink[ContentRecord]):
    delete_after_ack = True
    dead_letter_keeps_body = False

    def __init__(
        self,
        valkey: "redis.Redis",
        keys: ContentKeyStore,
        objects: ObjectStore,
        *,
        stream: str = CONTENT_STREAM,
        concurrency: int = 16,
        key_cache_size: int = 10_000,
        key_cache_ttl: float = 600.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(valkey, stream=stream, **kwargs)
        self.keys = keys
        self.objects = objects
        self._limit = asyncio.Semaphore(concurrency)
        # DEK 明文缓存：TTL 让销毁在有限时间内对所有 worker 生效
        self._cache: OrderedDict[_CacheKey, tuple[bytes | None, float]] = OrderedDict()
        self._cache_size = key_cache_size
        self._cache_ttl = key_cache_ttl

    def describe_error(self, err: Exception) -> str:
        # pydantic 的错误文本带 input_value，即正文；只保留字段位置与错误类型
        if isinstance(err, ValidationError):
            return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['type']}" for e in err.errors())[
                :500
            ]
        return type(err).__name__

    def parse(self, raw: str) -> ContentRecord:
        return ContentRecord.model_validate_json(raw)

    async def _data_key(self, record: ContentRecord) -> bytes | None:
        cache_key = (
            record.principal_kind.value,
            record.principal_id,
            content_day(record.occurred_at),
        )
        cached = self._cache.get(cache_key)
        now = time.monotonic()
        if cached is not None and cached[1] > now:
            self._cache.move_to_end(cache_key)
            return cached[0]
        dek = await self.keys.data_key(*cache_key, create=True)
        self._cache[cache_key] = (dek, now + self._cache_ttl)
        self._cache.move_to_end(cache_key)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return dek

    async def _store(self, record: ContentRecord) -> int:
        async with self._limit:
            dek = await self._data_key(record)
            if dek is None:
                logger.warning(
                    "data key destroyed, dropping late content call_id=%s day=%s",
                    record.call_id,
                    content_day(record.occurred_at),
                )
                return 0
            key = record_key(record)
            await self.objects.put(key, seal(dek, key, record))
            return 1

    async def write(self, items: list[ContentRecord]) -> int:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(self._store(record)) for record in items]
        return sum(task.result() for task in tasks)
