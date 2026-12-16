# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-api SmsDao / PhoneVerify, sms4j-core CoreMethodParamValidateProcessor,
# BlackListProcessor, RestrictedProcessor. Modified: rewritten in Python; counters use atomic
# increments instead of get-then-set; blacklist is a set instead of a cached list.
"""发送前拦截：号码与参数校验、黑名单、单号码发送限额（每日、每分钟）。"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from gw_sms.core import SmsError, SmsRateLimited

# 中国大陆手机号（可带 +86 / 86 前缀）；国际号码要求 E.164（+ 开头 8–15 位）
_CN_MOBILE = re.compile(r"^(?:\+?86)?1[3-9]\d{9}$")
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
_CN_PREFIXED = re.compile(r"^\+?86(1[3-9]\d{9})$")
BLACKLIST_KEY = "sms:blacklist:global"


def normalize_phone(phone: str) -> str:
    """去掉空格与连字符；中国大陆手机号统一为不带 +86 的 11 位（黑名单、限额按同一个键计）。"""
    phone = phone.strip().replace("-", "").replace(" ", "")
    match = _CN_PREFIXED.match(phone)
    return match.group(1) if match else phone


def is_valid_phone(phone: str) -> bool:
    """默认号码校验（sms4j ``PhoneVerify``）。"""
    phone = normalize_phone(phone)
    return bool(_CN_MOBILE.match(phone) or _E164.match(phone))


class SmsDao(Protocol):
    """限额计数与黑名单的存储（sms4j ``SmsDao``）。生产用 Valkey，测试用内存。"""

    async def incr(self, key: str, ttl_seconds: int) -> int:
        """自增并返回新值；键新建时设置过期时间。"""
        ...

    async def decr(self, key: str) -> None:
        """自减；减到 0 及以下时删除。"""
        ...

    async def is_member(self, key: str, value: str) -> bool: ...

    async def add_members(self, key: str, values: Iterable[str]) -> None: ...

    async def remove_members(self, key: str, values: Iterable[str]) -> None: ...


class MemoryDao:
    """进程内实现：单副本开发与测试用。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._counters: dict[str, tuple[int, float]] = {}
        self._sets: dict[str, set[str]] = {}
        self._clock = clock

    async def incr(self, key: str, ttl_seconds: int) -> int:
        now = self._clock()
        value, expires = self._counters.get(key, (0, now + ttl_seconds))
        if expires <= now:
            value, expires = 0, now + ttl_seconds
        self._counters[key] = (value + 1, expires)
        return value + 1

    async def decr(self, key: str) -> None:
        if key not in self._counters:
            return
        value, expires = self._counters[key]
        if value <= 1:
            del self._counters[key]
        else:
            self._counters[key] = (value - 1, expires)

    async def is_member(self, key: str, value: str) -> bool:
        return value in self._sets.get(key, set())

    async def add_members(self, key: str, values: Iterable[str]) -> None:
        self._sets.setdefault(key, set()).update(values)

    async def remove_members(self, key: str, values: Iterable[str]) -> None:
        self._sets.get(key, set()).difference_update(values)


class RedisDao:
    """Valkey / Redis 实现；client 为 redis.asyncio 客户端（鸭子类型，本包不依赖 redis）。"""

    def __init__(self, client: Any, prefix: str = "") -> None:
        self._r = client
        self._prefix = prefix

    def _k(self, key: str) -> str:
        return self._prefix + key

    async def incr(self, key: str, ttl_seconds: int) -> int:
        k = self._k(key)
        value = int(await self._r.incr(k))
        if value == 1:
            await self._r.expire(k, ttl_seconds)
        return value

    async def decr(self, key: str) -> None:
        k = self._k(key)
        if int(await self._r.decr(k)) <= 0:
            await self._r.delete(k)

    async def is_member(self, key: str, value: str) -> bool:
        return bool(await self._r.sismember(self._k(key), value))

    async def add_members(self, key: str, values: Iterable[str]) -> None:
        values = list(values)
        if values:
            await self._r.sadd(self._k(key), *values)

    async def remove_members(self, key: str, values: Iterable[str]) -> None:
        values = list(values)
        if values:
            await self._r.srem(self._k(key), *values)


class Processor(Protocol):
    """发送前置拦截器（sms4j ``CoreMethodProcessor``）。pre 抛 SmsError 即拒发。"""

    order: int

    async def pre(self, phones: list[str], template: str, params: Mapping[str, str]) -> None: ...

    async def failed(self, phones: list[str]) -> None:
        """整次发送最终失败：撤销 pre 里计入的状态（如限额计数）。"""
        ...


class ParamValidator:
    order = -100

    def __init__(self, verify: Callable[[str], bool] | None = is_valid_phone) -> None:
        self._verify = verify

    async def pre(self, phones: list[str], template: str, params: Mapping[str, str]) -> None:
        if not phones:
            raise SmsError("没有接收号码")
        if not template:
            raise SmsError("没有指定模板")
        for phone in phones:
            if not phone:
                raise SmsError("号码为空")
            if self._verify is not None and not self._verify(phone):
                raise SmsError(f"号码格式不正确：{mask_phone(phone)}")

    async def failed(self, phones: list[str]) -> None:
        return None


class Blacklist:
    order = 0

    def __init__(self, dao: SmsDao) -> None:
        self._dao = dao

    async def pre(self, phones: list[str], template: str, params: Mapping[str, str]) -> None:
        for phone in phones:
            if await self._dao.is_member(BLACKLIST_KEY, normalize_phone(phone)):
                raise SmsError(f"号码在黑名单中：{mask_phone(phone)}")

    async def failed(self, phones: list[str]) -> None:
        return None

    async def add(self, phones: Iterable[str]) -> None:
        await self._dao.add_members(BLACKLIST_KEY, [normalize_phone(p) for p in phones])

    async def remove(self, phones: Iterable[str]) -> None:
        await self._dao.remove_members(BLACKLIST_KEY, [normalize_phone(p) for p in phones])


@dataclass(frozen=True, slots=True)
class Limits:
    """单号码发送限额（sms4j ``accountMax`` / ``minuteMax``）；None 表示不限。"""

    per_day: int | None = None
    per_minute: int | None = None
    # 「每日」按此时区的自然日计
    timezone: str = "Asia/Shanghai"


class Restricted:
    """单号码每日、每分钟发送次数限额；超限或最终发送失败时撤销本次计数。"""

    order = 3

    def __init__(
        self,
        dao: SmsDao,
        limits: Limits,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._dao = dao
        self._limits = limits
        self._tz = ZoneInfo(limits.timezone)
        self._now = now or (lambda: datetime.now(self._tz))

    def _keys(self, phone: str) -> tuple[str, str]:
        phone = normalize_phone(phone)
        day = self._now().astimezone(self._tz).strftime("%Y%m%d")
        return f"sms:restricted:{phone}:day:{day}", f"sms:restricted:{phone}:minute"

    def _seconds_to_midnight(self) -> int:
        now = self._now().astimezone(self._tz)
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return max(1, int((midnight - now).total_seconds()))

    async def pre(self, phones: list[str], template: str, params: Mapping[str, str]) -> None:
        counted: list[str] = []
        try:
            for phone in phones:
                day_key, minute_key = self._keys(phone)
                if self._limits.per_day is not None:
                    counted.append(day_key)
                    if (
                        await self._dao.incr(day_key, self._seconds_to_midnight())
                        > self._limits.per_day
                    ):
                        raise SmsRateLimited(
                            f"号码今日短信已达上限：{mask_phone(phone)}",
                            self._seconds_to_midnight(),
                        )
                if self._limits.per_minute is not None:
                    counted.append(minute_key)
                    if await self._dao.incr(minute_key, 60) > self._limits.per_minute:
                        raise SmsRateLimited(f"号码发送过于频繁：{mask_phone(phone)}", 60)
        except SmsError:
            for key in counted:
                await self._dao.decr(key)
            raise

    async def failed(self, phones: list[str]) -> None:
        for phone in phones:
            day_key, minute_key = self._keys(phone)
            if self._limits.per_day is not None:
                await self._dao.decr(day_key)
            if self._limits.per_minute is not None:
                await self._dao.decr(minute_key)


def mask_phone(phone: str) -> str:
    """日志与错误信息里的号码脱敏：保留前 3 后 4。"""
    phone = normalize_phone(phone)
    return phone if len(phone) < 8 else f"{phone[:3]}****{phone[-4:]}"
