"""套餐、额度窗口与令牌限额（方案 5.7）。纯计算：解析套餐定义、算窗口计数字段、估算与计量。

一个套餐是若干**额度桶**：`{模型范围, 上限, 计量单位, 窗口}`。客户组织购买套餐后，每个桶在
有效期内按窗口提供用量；调用优先从套餐桶扣（整笔调用落在一个桶里，桶余量不够就整笔走余额），
再按「赠送 → 实付 → 授信」扣余额。

窗口计数放在 Valkey 哈希里，每个字段是一个时间片的用量：
- rolling_5h：5 分钟一片，最近 60 片
- weekly_7d：1 小时一片，最近 168 片
- daily / monthly：北京时间的自然日 / 自然月，一个字段
- lifetime：整个有效期，一个字段

字段名由本模块统一计算，网关预扣、worker 结算与重建都用同一套名字。
令牌限额（日、月、总）按令牌在余额上实际扣的金额计数，套餐覆盖的调用不计入。
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum
from typing import Any

from gw_domain.pricing import Usage

BILLING_TZ = timezone(timedelta(hours=8))
"""自然日、自然月按北京时间（无夏令时）。"""

ALL_MODELS = "*"
MAX_BUCKETS = 8


class PlanError(ValueError):
    pass


class Unit(StrEnum):
    MICROS = "micros"  # 按售价计的金额（微元）
    TOKENS = "tokens"  # 全部 token 之和
    REQUESTS = "requests"  # 调用次数


class Window(StrEnum):
    ROLLING_5H = "rolling_5h"
    DAILY = "daily"
    WEEKLY_7D = "weekly_7d"
    MONTHLY = "monthly"
    LIFETIME = "lifetime"


_ROLLING: dict[Window, tuple[int, int, str]] = {
    # 窗口：(时间片秒数, 片数, 字段前缀)
    Window.ROLLING_5H: (300, 60, "r"),
    Window.WEEKLY_7D: (3600, 168, "h"),
}


@dataclass(frozen=True, slots=True)
class BucketSpec:
    models: tuple[str, ...]
    unit: Unit
    limit: int
    window: Window

    def covers(self, model: str) -> bool:
        return ALL_MODELS in self.models or model in self.models

    def to_dict(self) -> dict[str, Any]:
        return {
            "models": list(self.models),
            "unit": self.unit.value,
            "limit": self.limit,
            "window": self.window.value,
        }


@dataclass(frozen=True, slots=True)
class PlanSpec:
    code: str
    name: str
    price_micros: int
    duration_days: int
    buckets: tuple[BucketSpec, ...]


def _int(raw: Any, where: str, *, minimum: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        raise PlanError(f"{where} must be an integer >= {minimum}")
    return raw


def parse_bucket(raw: Any, where: str = "bucket") -> BucketSpec:
    if not isinstance(raw, dict):
        raise PlanError(f"{where} must be an object")
    unknown = set(raw) - {"models", "unit", "limit", "window"}
    if unknown:
        raise PlanError(f"{where} has unknown fields {sorted(unknown)}")
    models = raw.get("models")
    if (
        not isinstance(models, list)
        or not models
        or not all(isinstance(m, str) and m.strip() for m in models)
    ):
        raise PlanError(f"{where}.models must be a non-empty list of model names or '*'")
    try:
        unit = Unit(str(raw.get("unit")))
        window = Window(str(raw.get("window")))
    except ValueError as exc:
        raise PlanError(f"{where}: {exc}") from exc
    return BucketSpec(
        models=tuple(dict.fromkeys(m.strip() for m in models)),
        unit=unit,
        limit=_int(raw.get("limit"), f"{where}.limit", minimum=1),
        window=window,
    )


def parse_plan(raw: Any) -> PlanSpec:
    if not isinstance(raw, dict):
        raise PlanError("plan must be an object")
    code, name = raw.get("code"), raw.get("name")
    if not isinstance(code, str) or not code or len(code) > 64 or not code.isascii():
        raise PlanError("code must be 1-64 ASCII characters")
    if not isinstance(name, str) or not name.strip():
        raise PlanError("name must be a non-empty string")
    buckets = raw.get("buckets")
    if not isinstance(buckets, list) or not 1 <= len(buckets) <= MAX_BUCKETS:
        raise PlanError(f"buckets must be a list of 1-{MAX_BUCKETS} buckets")
    return PlanSpec(
        code=code,
        name=name.strip(),
        price_micros=_int(raw.get("price_micros"), "price_micros", minimum=0),
        duration_days=_int(raw.get("duration_days"), "duration_days", minimum=1),
        buckets=tuple(parse_bucket(b, f"buckets[{i}]") for i, b in enumerate(buckets)),
    )


def _aware(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now


def window_fields(window: Window, now: datetime) -> tuple[str, tuple[str, ...]]:
    """(本次计入的字段, 判断余量时要累加的全部字段)。"""
    now = _aware(now)
    if window in _ROLLING:
        size, count, prefix = _ROLLING[window]
        slot = int(now.timestamp()) // size
        fields = tuple(f"{prefix}{slot - i}" for i in range(count))
        return fields[0], fields
    if window is Window.DAILY:
        field = day_field(now)
    elif window is Window.MONTHLY:
        field = month_field(now)
    else:
        field = "all"
    return field, (field,)


def billing_date(at: datetime) -> date:
    return _aware(at).astimezone(BILLING_TZ).date()


def day_field(at: datetime | date) -> str:
    d = at if isinstance(at, date) and not isinstance(at, datetime) else billing_date(at)
    return f"d{d:%Y%m%d}"


def month_field(at: datetime | date) -> str:
    d = at if isinstance(at, date) and not isinstance(at, datetime) else billing_date(at)
    return f"m{d:%Y%m}"


def from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def estimate_units(unit: Unit, *, reserve_micros: int, prompt_bytes: int, max_output: int) -> int:
    """预扣时按桶的计量单位估算用量上界（与金额预扣同一口径）。"""
    if unit is Unit.MICROS:
        return reserve_micros
    if unit is Unit.TOKENS:
        return prompt_bytes + max_output
    return 1


def actual_units(unit: Unit, *, list_micros: int, usage: Usage) -> int:
    """结算时的实际用量。list_micros 是按售价算出的金额（套餐覆盖时不从余额扣）。"""
    if unit is Unit.MICROS:
        return list_micros
    if unit is Unit.TOKENS:
        return (
            usage.input_tokens
            + usage.cache_read_tokens
            + usage.cache_write_tokens
            + usage.output_tokens
            + usage.reasoning_tokens
        )
    return 1


@dataclass(frozen=True, slots=True)
class TokenLimits:
    """令牌限额，单位微元；None 表示不限。"""

    daily: int | None = None
    monthly: int | None = None
    total: int | None = None

    def __post_init__(self) -> None:
        for name in ("daily", "monthly", "total"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise PlanError(f"{name} limit must be positive")

    @property
    def any(self) -> bool:
        return any(v is not None for v in (self.daily, self.monthly, self.total))


def spend_fields(at: datetime | date) -> tuple[str, str, str]:
    """令牌消费计数的三个字段：当日、当月、累计。"""
    return day_field(at), month_field(at), "all"
