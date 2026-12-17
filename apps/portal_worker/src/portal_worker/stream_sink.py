"""Valkey Stream 消费组的通用消费循环（ADR-0012）。

语义是「至少一次」：子类写入成功后才 XACK，进程在两者之间崩溃会重复投递，写入必须幂等。
消息处理顺序：
  1. 启动时先处理本消费者名下未确认的消息（上次崩溃留下的）
  2. 周期性接管闲置过久的其他消费者的未确认消息（XAUTOCLAIM）
  3. 读取新消息
无法解析的消息转入死信流并确认，避免卡住整个消费组。任何故障都退避重试，未确认的消息不会丢。
"""

import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod
from typing import Any

import redis.asyncio as redis
from pydantic import ValidationError

from portal_worker.metrics import STREAM_DEAD_LETTERS, STREAM_FAILURES, STREAM_WRITTEN

logger = logging.getLogger("portal_worker.stream_sink")

DEAD_LETTER_SUFFIX = ":dead"


def _decode(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class StreamSink[T](ABC):
    """子类实现 parse（解析一条消息）与 write（批量写入）。"""

    # 确认后删除消息：消息含正文等敏感数据时不应在 Valkey 中留存
    delete_after_ack = False
    # 死信是否保留原始消息体；含敏感数据时只记录消息 id 与错误
    dead_letter_keeps_body = True

    def __init__(
        self,
        valkey: "redis.Redis",
        *,
        stream: str,
        group: str,
        consumer: str,
        batch_size: int = 500,
        block_ms: int = 1000,
        claim_idle_ms: int = 300_000,
        retry_delay: float = 5.0,
    ) -> None:
        self.valkey = valkey
        self.group = group
        self.consumer = consumer
        self.stream = stream
        self.batch_size = batch_size
        self.block_ms = block_ms
        self.claim_idle_ms = claim_idle_ms
        self.retry_delay = retry_delay
        # 带标签的计数器第一次 inc() 才出现；先建成 0，告警的 increase() 才能看到第一条死信
        for counter in (STREAM_WRITTEN, STREAM_FAILURES, STREAM_DEAD_LETTERS):
            counter.labels(stream)

    async def ensure_group(self) -> None:
        try:
            await self.valkey.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def describe_error(self, err: Exception) -> str:
        """写入死信与日志的错误描述。消息含敏感数据时须覆盖，避免错误文本回显输入。"""
        return str(err)[:500]

    @abstractmethod
    def parse(self, raw: str) -> T:
        """解析消息体；抛 ValidationError / ValueError / TypeError 的消息进死信。"""

    @abstractmethod
    async def write(self, items: list[T]) -> int:
        """幂等地写入一批，返回写入条数。失败时抛出，整批消息保持未确认。"""

    async def _handle(self, messages: list[tuple[Any, dict[Any, Any]]]) -> int:
        """写入一批消息并确认。返回写入条数。"""
        if not messages:
            return 0
        items: list[T] = []
        ack_ids: list[Any] = []
        dead: list[tuple[Any, Any, Exception]] = []
        for message_id, fields in messages:
            ack_ids.append(message_id)
            raw = fields.get(b"event", fields.get("event"))
            try:
                items.append(self.parse(_decode(raw)))
            except (ValidationError, ValueError, TypeError) as exc:
                dead.append((message_id, raw, exc))
        written = await self.write(items) if items else 0
        for message_id, raw, err in dead:
            error = self.describe_error(err)
            logger.error(
                "dead-lettering %s message %s: %s", self.stream, _decode(message_id), error
            )
            entry: dict[Any, Any] = {"message_id": _decode(message_id), "error": error}
            if self.dead_letter_keeps_body:
                entry["event"] = _decode(raw) if raw is not None else ""
            await self.valkey.xadd(self.stream + DEAD_LETTER_SUFFIX, entry)
            STREAM_DEAD_LETTERS.labels(self.stream).inc()
        if self.delete_after_ack:
            # MULTI/EXEC：确认与删除要么都生效要么都不生效。若先确认后崩溃，
            # 消息已不在待确认列表里，再也不会被处理，明文会一直留在流中
            async with self.valkey.pipeline(transaction=True) as pipe:
                pipe.xack(self.stream, self.group, *ack_ids)
                pipe.xdel(self.stream, *ack_ids)
                await pipe.execute()
        else:
            await self.valkey.xack(self.stream, self.group, *ack_ids)
        STREAM_WRITTEN.labels(self.stream).inc(written)
        return written

    async def drain_own_pending(self) -> int:
        """处理本消费者名下未确认的消息（如上次崩溃留下的）。"""
        total = 0
        while True:
            response: Any = await self.valkey.xreadgroup(
                self.group, self.consumer, {self.stream: "0"}, count=self.batch_size
            )
            messages = response[0][1] if response else []
            if not messages:
                return total
            total += await self._handle(messages)

    async def claim_stale(self) -> int:
        """接管其他消费者闲置过久的未确认消息并处理。"""
        total, start = 0, "0-0"
        while True:
            claimed: Any = await self.valkey.xautoclaim(
                self.stream,
                self.group,
                self.consumer,
                min_idle_time=self.claim_idle_ms,
                start_id=start,
                count=self.batch_size,
            )
            next_start, messages = claimed[0], claimed[1]
            total += await self._handle(messages)
            start = _decode(next_start)
            if start == "0-0":
                return total

    async def poll_once(self) -> int:
        response: Any = await self.valkey.xreadgroup(
            self.group,
            self.consumer,
            {self.stream: ">"},
            count=self.batch_size,
            block=self.block_ms,
        )
        messages = response[0][1] if response else []
        return await self._handle(messages)

    async def run(self, stop: asyncio.Event, claim_every: float = 60.0) -> None:
        """消费直到 stop 被设置。任何故障（含启动时 Valkey/ClickHouse 不可用）都退避重试。

        每次（重新）进入正常消费前，先处理本消费者名下未确认的消息，保证它们先于新消息写入。
        """
        loop = asyncio.get_running_loop()
        recovered = False
        next_claim = 0.0
        while not stop.is_set():
            try:
                if not recovered:
                    await self.ensure_group()
                    await self.drain_own_pending()
                    recovered = True
                if loop.time() >= next_claim:
                    await self.claim_stale()
                    next_claim = loop.time() + claim_every
                await self.poll_once()
            except Exception:  # 未确认的消息不会丢，退避后从恢复步骤重来
                logger.exception("%s sink iteration failed; retrying", self.stream)
                STREAM_FAILURES.labels(self.stream).inc()
                recovered = False
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.retry_delay)
