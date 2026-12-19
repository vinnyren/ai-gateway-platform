"""部门成本分摊报表（方案 5.15）。

数据来自 ClickHouse 的 usage_daily（portal_worker 每 10 分钟从 usage_event 重算最近几天），
按报表时区切日。这里只做区间汇总、按维度分组，并从门户库补上部门、项目、令牌、员工的名称。
金额全程为整数微元，导出时再格式化成元（不经过 float）。
"""

import csv
import enum
import io
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse
from gw_domain.money import MICRO_PER_YUAN
from portal_api.models import ApiToken, Department, Employee, Project

MAX_RANGE_DAYS = 366
NO_PROJECT_LABEL = "（未归属项目）"


class Dimension(enum.StrEnum):
    DEPARTMENT = "department"
    PROJECT = "project"
    TOKEN = "token"
    EMPLOYEE = "employee"
    MODEL = "model"
    CHANNEL = "channel"
    DAY = "day"


# 维度 → usage_daily 中的列表达式。只从这张白名单取，不拼接外部输入
_COLUMNS: Mapping[Dimension, str] = {
    Dimension.DEPARTMENT: "principal_id",
    Dimension.PROJECT: "project_id",
    Dimension.TOKEN: "token_id",
    Dimension.EMPLOYEE: "employee_id",
    Dimension.MODEL: "model",
    Dimension.CHANNEL: "channel_id",
    Dimension.DAY: "toString(day)",
}

METRICS = (
    "calls",
    "failed_calls",
    "input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cost_micros",
)

QUALITY = ("cost_missing_calls", "cost_unknown_calls")

_REPORT_SQL = """
SELECT {key} AS key, {sums}, toString(max(computed_at)) AS computed_at,
       sum(ifNull(cost_missing_calls, 0)) AS cost_missing_calls,
       sum(unknown_calls) AS cost_unknown_calls
FROM (
    SELECT *, if(isNull(cost_missing_calls), calls, 0) AS unknown_calls
    FROM usage_daily FINAL
    WHERE principal_kind = 'department'
      AND day >= {{start:Date}} AND day < {{end:Date}}
      {department_filter}
)
GROUP BY key
ORDER BY cost_micros DESC, key
"""


class ReportError(ValueError):
    pass


@dataclass(frozen=True)
class CostRow:
    key: str
    label: str
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_micros: int = 0
    cost_missing_calls: int = 0
    cost_unknown_calls: int = 0


@dataclass(frozen=True)
class CostReport:
    start: date
    end: date  # 不含
    group_by: Dimension
    department_id: uuid.UUID | None
    rows: list[CostRow]
    total: CostRow
    computed_at: datetime | None = field(default=None)  # 所含汇总行最后一次重算的时间（UTC）


def yuan(micros: int) -> str:
    """微元 → 元的十进制字符串，保留 6 位小数，不经过 float。"""
    sign = "-" if micros < 0 else ""
    whole, frac = divmod(abs(micros), MICRO_PER_YUAN)
    return f"{sign}{whole}.{frac:06d}"


def check_range(start: date, end: date) -> None:
    if end <= start:
        raise ReportError("end must be after start")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ReportError(f"range must not exceed {MAX_RANGE_DAYS} days")


async def department_costs(
    ch: ClickHouse,
    session: AsyncSession,
    start: date,
    end: date,
    group_by: Dimension,
    department_id: uuid.UUID | None = None,
) -> CostReport:
    """[start, end) 内部门令牌产生的成本，按 group_by 分组；department_id 为空时含所有部门。"""
    check_range(start, end)
    params: dict[str, Any] = {"start": start.isoformat(), "end": end.isoformat()}
    department_filter = ""
    if department_id is not None:
        department_filter = "AND principal_id = {department:String}"
        params["department"] = str(department_id)
    sql = _REPORT_SQL.format(
        key=_COLUMNS[group_by],
        sums=", ".join(f"sum({m}) AS {m}" for m in METRICS),
        department_filter=department_filter,
    )
    raw = await ch.query(sql, params)
    labels = await _labels(session, group_by, (r["key"] for r in raw))
    rows = [
        CostRow(
            key=r["key"],
            label=labels.get(r["key"], r["key"]),
            **{m: int(r[m]) for m in METRICS + QUALITY},
        )
        for r in raw
    ]
    total = CostRow(
        key="", label="合计", **{m: sum(getattr(r, m) for r in rows) for m in METRICS + QUALITY}
    )
    # 只看本报表覆盖到的汇总行：区间外、其他部门的重算时间与这份数据无关
    computed_at = max(
        (datetime.fromisoformat(r["computed_at"]).replace(tzinfo=UTC) for r in raw), default=None
    )
    return CostReport(start, end, group_by, department_id, rows, total, computed_at)


def _uuids(keys: Iterable[str]) -> list[uuid.UUID]:
    out = []
    for key in keys:
        try:
            out.append(uuid.UUID(key))
        except ValueError:
            continue
    return out


async def _labels(
    session: AsyncSession, group_by: Dimension, keys: Iterable[str]
) -> dict[str, str]:
    keys = list(keys)
    table: Any
    match group_by:
        case Dimension.DEPARTMENT:
            table, column = Department, Department.name
        case Dimension.PROJECT:
            table, column = Project, Project.name
        case Dimension.TOKEN:
            table, column = ApiToken, ApiToken.alias
        case Dimension.EMPLOYEE:
            table, column = Employee, Employee.display_name
        case _:
            return {}
    ids = _uuids(keys)
    labels: dict[str, str] = {}
    if ids:
        result = await session.execute(select(table.id, column).where(table.id.in_(ids)))
        labels = {str(row_id): name for row_id, name in result.all()}
    if group_by is Dimension.PROJECT:
        labels[""] = NO_PROJECT_LABEL
    return labels


_CSV_HEADER = {
    "key": "维度ID",
    "label": "名称",
    "calls": "调用次数",
    "failed_calls": "失败次数",
    "input_tokens": "输入tokens",
    "cache_read_tokens": "缓存读tokens",
    "cache_write_tokens": "缓存写tokens",
    "output_tokens": "输出tokens",
    "reasoning_tokens": "推理tokens",
    "cost_missing_calls": "成本缺报次数",
    "cost_unknown_calls": "成本状态未知次数",
}


def _cell(value: str) -> str:
    """防 CSV 公式注入：名称由部门管理员填写，以公式字符开头时加单引号。"""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def to_csv(report: CostReport) -> str:
    """UTF-8 带 BOM（Excel 直接打开不乱码），末行为合计。"""
    buf = io.StringIO()
    buf.write("﻿")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([*_CSV_HEADER.values(), "成本(元)"])
    for row in [*report.rows, report.total]:
        writer.writerow(
            [_cell(str(getattr(row, k))) for k in _CSV_HEADER] + [yuan(row.cost_micros)]
        )
    return buf.getvalue()
