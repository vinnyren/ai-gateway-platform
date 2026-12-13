import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class DepartmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class DepartmentOut(_Out):
    id: uuid.UUID
    name: str
    status: str
    litellm_team_id: str | None
    budget_micros: int | None
    budget_period: str | None
    retain_content: bool
    budget_suspended: bool  # 门户对账发现本周期超额而停用


class EmployeeIn(BaseModel):
    idp_subject: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=100)


class EmployeeOut(_Out):
    id: uuid.UUID
    department_id: uuid.UUID
    idp_subject: str
    display_name: str
    status: str


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ProjectOut(_Out):
    id: uuid.UUID
    department_id: uuid.UUID
    name: str


class RoleBindingIn(BaseModel):
    employee_id: uuid.UUID
    role: str = Field(pattern="^dept_admin$")


class RoleBindingOut(_Out):
    id: uuid.UUID
    employee_id: uuid.UUID
    department_id: uuid.UUID
    role: str


class TokenIn(BaseModel):
    alias: str = Field(min_length=1, max_length=100)
    models: list[str] = Field(default_factory=list, max_length=50)
    project_id: uuid.UUID | None = None
    # 为空表示给自己签发；给他人签发需要 token:manage
    employee_id: uuid.UUID | None = None


class TokenOut(_Out):
    id: uuid.UUID
    department_id: uuid.UUID
    employee_id: uuid.UUID
    project_id: uuid.UUID | None
    alias: str
    models: list[str]
    status: str
    created_at: datetime
    revoked_at: datetime | None


class IssuedTokenOut(TokenOut):
    key: str = Field(description="明文密钥，只在签发时返回这一次")


class MeOut(BaseModel):
    subject: str
    realm: str
    platform_roles: list[str]
    employee: EmployeeOut | None


class AnchorReportOut(BaseModel):
    ok: bool
    checked: int  # 核对过的锚点个数
    latest_key: str | None
    latest_tail_id: int | None
    problems: list[str]


class ChainReportOut(BaseModel):
    ok: bool  # 链本身完整，且（配置了锚点存储时）所有锚点都对得上
    checked: int
    first_bad_id: int | None
    tail_hash: str
    anchors: AnchorReportOut | None = None  # 未配置锚点存储时为空


class BudgetRequestIn(BaseModel):
    amount_micros: int | None = Field(default=None, gt=0, description="周期内成本上限，整数微元")
    period: str | None = Field(
        default=None, description="1d / 1w / 1mo；与金额同时为空表示取消预算"
    )
    reason: str = Field(min_length=1, max_length=2000)


class ApprovalOut(_Out):
    id: uuid.UUID
    type: str
    target_type: str
    target_id: str
    department_id: uuid.UUID | None
    payload: dict[str, object]
    current: dict[str, object] | None
    reason: str
    status: str
    maker: str
    checker: str | None
    decision_note: str | None
    created_at: datetime
    decided_at: datetime | None
    applied_at: datetime | None


class DecisionIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class RejectIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)
