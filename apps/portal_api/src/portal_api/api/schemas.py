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


class ChainReportOut(BaseModel):
    ok: bool
    checked: int
    first_bad_id: int | None
    tail_hash: str
