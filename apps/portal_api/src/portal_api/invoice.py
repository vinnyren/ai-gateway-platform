"""供应商凭证原币核算。日汇总只标识部门和渠道，同组不能拆给多份合同。"""

from collections import defaultdict
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gw_domain.money import MICRO_PER_YUAN
from portal_api.cost_report import yuan

Amount = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,6})?$")]
GroupKey = tuple[str, str]
MAX_MICROS = 2**63 - 1


class InvoiceLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    department_id: str = Field(min_length=1, max_length=100)
    channel_id: str = Field(min_length=1, max_length=128)
    supplier: str = Field(min_length=1, max_length=100)
    contract_version: str = Field(min_length=1, max_length=80)
    line_no: str = Field(min_length=1, max_length=80)
    currency: str = Field(pattern="^[A-Z]{3}$")
    original: Amount
    deduction: Amount
    fx_rate: str = Field(pattern=r"^[0-9]{1,6}(\.[0-9]{1,8})?$")
    adjustment_reason: str = Field(max_length=500)

    @property
    def group(self) -> GroupKey:
        return self.department_id, self.channel_id

    @property
    def basis(self) -> tuple[str, str, str]:
        return self.supplier, self.contract_version, self.currency

    @property
    def micros(self) -> int:
        original = int((Decimal(self.original) - Decimal(self.deduction)) * MICRO_PER_YUAN)
        rate = int(Decimal(self.fx_rate) * 100_000_000)
        return (original * rate + 50_000_000) // 100_000_000

    @model_validator(mode="after")
    def valid(self) -> Self:
        if Decimal(self.deduction) > Decimal(self.original):
            raise ValueError("抵扣不能超过原币金额")
        if Decimal(self.deduction) and not self.adjustment_reason:
            raise ValueError("有抵扣时必须说明调整原因")
        rate = Decimal(self.fx_rate)
        if rate <= 0 or (self.currency == "CNY" and rate != 1):
            raise ValueError("汇率须为正数，人民币汇率须为 1")
        if self.micros > MAX_MICROS:
            raise ValueError("折算金额超限")
        return self


class Tolerance(BaseModel):
    version: int
    reference: str
    basis_points: int


DEMO = Tolerance(version=0, reference="演示", basis_points=50)


class AllocationRow(BaseModel):
    department_id: str
    department: str
    project_id: str
    project: str
    model: str
    channel_id: str
    calls: int
    cost_micros: int
    missing_calls: int
    unknown_calls: int
    issue: str | None
    detail_version: str = ""

    @property
    def group(self) -> GroupKey:
        return self.department_id, self.channel_id


class GroupCheck(BaseModel):
    department_id: str
    department: str
    channel_id: str
    estimated_yuan: str
    invoice_yuan: str | None
    difference_yuan: str | None
    issue: str | None
    lines: list[InvoiceLine]


def allocate(costs: list[int], invoice: int) -> list[int]:
    """按成本比例分摊，微元尾差按最大余数补齐，同余数沿用维度排序。"""
    total = sum(costs)
    if total <= 0 or invoice <= 0 or any(c < 0 for c in costs):
        raise ValueError("分摊依据无效")
    shares = [divmod(c * invoice, total) for c in costs]
    amounts = [whole for whole, _ in shares]
    ordered = sorted(range(len(costs)), key=lambda i: shares[i][1], reverse=True)
    for index in ordered[: invoice - sum(amounts)]:
        amounts[index] += 1
    return amounts


def reconcile(
    rows: list[AllocationRow], lines: list[InvoiceLine], invoice: int | None, policy: Tolerance
) -> tuple[list[GroupCheck], list[str]]:
    by_group: dict[GroupKey, list[int]] = defaultdict(list)
    for i, row in enumerate(rows):
        by_group[row.group].append(i)
    invoices: dict[GroupKey, list[InvoiceLine]] = defaultdict(list)
    for line in lines:
        invoices[line.group].append(line)
    checks = []
    allocated = [yuan(0)] * len(rows)
    for (dept, channel), indexes in by_group.items():
        group_lines = invoices[dept, channel]
        costs = [rows[i].cost_micros for i in indexes]
        cost = sum(costs)
        actual = sum(line.micros for line in group_lines) if group_lines else None
        if not lines and len(by_group) == 1:
            actual = invoice
        issue = None
        if not channel:
            issue = "用量缺少渠道"
        elif actual is None:
            issue = "缺少账单行"
        elif cost != actual and abs(cost - actual) * 10_000 >= actual * policy.basis_points:
            issue = "差异达到或超过容差"
        elif actual and all(c >= 0 for c in costs):
            for i, share in zip(indexes, allocate(costs, actual), strict=True):
                allocated[i] = yuan(share)
        checks.append(
            GroupCheck(
                department_id=dept,
                department=rows[indexes[0]].department,
                channel_id=channel,
                estimated_yuan=yuan(cost),
                invoice_yuan=yuan(actual) if actual is not None else None,
                difference_yuan=yuan(cost - actual) if actual is not None else None,
                issue=issue,
                lines=group_lines,
            )
        )
    return checks, allocated
