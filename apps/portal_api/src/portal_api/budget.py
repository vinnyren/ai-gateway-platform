"""部门预算（方案 5.15、ADR-0009）：门户为准，经审批修改，投影为 LiteLLM team 原生预算。"""

import uuid
from typing import Any

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.models import Approval, BudgetPeriod, Department
from portal_api.projection import project_department


class BudgetChange(BaseModel):
    """把预算设为给定值；两者都为空表示取消预算。"""

    amount_micros: int | None = Field(default=None, gt=0)
    period: BudgetPeriod | None = None

    @model_validator(mode="after")
    def _both_or_neither(self) -> "BudgetChange":
        if (self.amount_micros is None) != (self.period is None):
            raise ValueError("amount_micros and period must be set together")
        return self


def _budget_state(department: Department) -> dict[str, Any]:
    return {
        "amount_micros": department.budget_micros,
        "period": department.budget_period.value if department.budget_period else None,
    }


async def _load(session: AsyncSession, target_id: str, *, lock: bool = False) -> Department:
    department = await session.get(
        Department, uuid.UUID(target_id), with_for_update=lock, populate_existing=lock
    )
    if department is None:
        raise ApprovalError(404, "department not found")
    return department


async def _snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    return _budget_state(await _load(session, target_id))


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    target_id = approval.target_id
    assert isinstance(payload, BudgetChange)
    department = await _load(session, target_id, lock=True)
    before = _budget_state(department)
    department.budget_micros = payload.amount_micros
    department.budget_period = payload.period
    return before, _budget_state(department)


async def _project(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    # 持部门行锁直到投影所在事务结束：与 _apply 用同一把锁，保证「读取预算 → 写入网关」
    # 不会与另一张审批的生效交错，较旧的预算不会覆盖较新的预算
    await project_department(litellm, await _load(session, target_id, lock=True))


DEPARTMENT_BUDGET = register(
    ApprovalKind(
        type="department_budget",
        target_type="department",
        payload_model=BudgetChange,
        submit_permission=("budget", "request"),
        decide_permission=("budget", "approve"),
        snapshot=_snapshot,
        apply=_apply,
        project=_project,
        department_of=uuid.UUID,
    )
)
