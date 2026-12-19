"""双周校准。对比相同计价单位、相同币种的厂商快照，不改动售价或发起审批。"""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.price_book import PriceBook, PriceBookError, Rule, parse_rule, rule_to_spec
from portal_api.models import AuditLog

ACTION = "price_book.calibrate"


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source: str = Field(min_length=1, max_length=180)
    as_of: date
    models: dict[str, dict[str, Any]] = Field(default_factory=dict)
    channels: dict[str, dict[str, Any]] = Field(default_factory=dict)


class Difference(BaseModel):
    kind: Literal["models", "channels"]
    name: str
    changed: list[str]
    current: dict[str, Any] | None
    published: dict[str, Any] | None


class Summary(BaseModel):
    source: str
    as_of: date
    checked_at: datetime
    version: int
    compared: int
    changed: int
    missing: int
    new: int


class Report(Summary):
    differences: list[Difference]


async def last_check(session: AsyncSession, version: int) -> Summary | None:
    record = await session.scalar(
        select(AuditLog.after)
        .where(
            AuditLog.action == ACTION,
            AuditLog.resource_type == "price_book",
            AuditLog.resource_id == str(version),
        )
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    return Summary.model_validate(record) if record else None


def compare(book: PriceBook, version: int, snapshot: Snapshot, now: datetime) -> Report:
    count = len(snapshot.models) + len(snapshot.channels)
    if count == 0 or count > 2000 or snapshot.as_of > now.date():
        raise PriceBookError("请提供 1 至 2000 条模型或渠道价格，快照日期不得晚于今天")
    report = Report(
        version=version,
        source=snapshot.source,
        as_of=snapshot.as_of,
        checked_at=now,
        compared=0,
        changed=0,
        missing=0,
        new=0,
        differences=[],
    )

    def measure(
        kind: Literal["models", "channels"],
        rules: dict[str, Rule],
        prices: dict[str, dict[str, Any]],
    ) -> None:
        for name in sorted(rules.keys() | prices.keys()):
            if not name.strip() or len(name) > 200:
                raise PriceBookError("名称为空或过长")
            cur = rules.get(name)
            pub = parse_rule(prices[name], name) if name in prices else None
            before = rule_to_spec(cur.rule, cur.currency) if cur else None
            after = rule_to_spec(pub.rule, pub.currency) if pub else None
            if before is None:
                report.new += 1
                changed = ["新增报价"]
            elif after is None:
                report.missing += 1
                changed = ["缺少报价"]
            else:
                report.compared += 1
                if before == after:
                    continue
                report.changed += 1
                changed = sorted(k for k in before if before[k] != after[k])
            report.differences.append(
                Difference(kind=kind, name=name, current=before, published=after, changed=changed)
            )

    measure("models", {k: m.base_cost for k, m in book.models.items()}, snapshot.models)
    measure("channels", {k: c.cost for k, c in book.channels.items()}, snapshot.channels)
    return report
