"""月结账单与逾期（方案 5.9、7.4），纯计算。

账期是北京时间（`gw_domain.plans.BILLING_TZ`）的自然月，记作 ``YYYY-MM``。

账单金额按「累计应收」推出，不按账期内的流水相加：

    本期合计 = 截至账期末的累计应收（应收科目上除核销外的全部借记） − 此前各期账单的应付合计
    应付     = 本期合计向下取整到分（不足一分的零头留到下期）；本期合计 ≤ 0 时应付为 0

这样晚于账期末才提交、但记在上一账期的流水，会自然进入下一期账单，不会漏账；
各期应付之和永远不超过累计应收，零头也不会丢。
"""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from gw_domain.plans import BILLING_TZ

FEN_MICROS = 10_000
DEFAULT_PAYMENT_TERMS_DAYS = 15  # 出账后多少天内付款
DEFAULT_OVERDUE_GRACE_DAYS = 15  # 过了付款期限再多少天停用（方案 5.9：财务配置，默认 15 天）


class StatementStatus(StrEnum):
    ISSUED = "issued"  # 已出账、未结清
    SETTLED = "settled"  # 已结清（含应付为 0 的账单）


@dataclass(frozen=True)
class Period:
    year: int
    month: int

    @classmethod
    def parse(cls, text: str) -> "Period":
        try:
            year, month = (int(part) for part in text.split("-"))
        except ValueError as exc:
            raise ValueError(f"period must be YYYY-MM, got {text!r}") from exc
        if not (2000 <= year <= 9999 and 1 <= month <= 12) or len(text) != 7:
            raise ValueError(f"period must be YYYY-MM, got {text!r}")
        return cls(year, month)

    @classmethod
    def of(cls, day: date) -> "Period":
        return cls(day.year, day.month)

    def __str__(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"

    @property
    def first_day(self) -> date:
        return date(self.year, self.month, 1)

    @property
    def last_day(self) -> date:
        return date(self.year, self.month, calendar.monthrange(self.year, self.month)[1])

    @property
    def next(self) -> "Period":
        return Period.of(self.last_day + timedelta(days=1))

    @property
    def previous(self) -> "Period":
        return Period.of(self.first_day - timedelta(days=1))

    @property
    def start(self) -> datetime:
        """账期起点（含），带时区。"""
        return datetime(self.year, self.month, 1, tzinfo=BILLING_TZ)

    @property
    def end(self) -> datetime:
        """账期终点（不含），即下一账期起点。"""
        return self.next.start

    @property
    def issue_date(self) -> date:
        """出账日：账期结束后的第一天。"""
        return self.next.first_day


def last_closed_period(now: datetime) -> Period:
    """``now`` 时最近一个已结束的账期。"""
    return Period.of(now.astimezone(BILLING_TZ).date()).previous


@dataclass(frozen=True)
class Amounts:
    total_micros: int  # 本期合计（可为负：调减超过新增）
    amount_due_micros: int  # 应付：整分，≥ 0


def amounts(cumulative_receivable_micros: int, billed_before_micros: int) -> Amounts:
    total = cumulative_receivable_micros - billed_before_micros
    due = total - total % FEN_MICROS if total > 0 else 0
    return Amounts(total, due)


def due_date(issue: date, payment_terms_days: int) -> date:
    if payment_terms_days < 0:
        raise ValueError("payment terms must be non-negative")
    return issue + timedelta(days=payment_terms_days)


def is_overdue(due: date, today: date, grace_days: int, waived_until: date | None = None) -> bool:
    """过了付款期限再 grace_days 天仍未结清即逾期；人工豁免期内不算。"""
    if waived_until is not None and today <= waived_until:
        return False
    return today > due + timedelta(days=grace_days)
