"""LiteLLM 1.113.3 客户管理。仅调用客户与旧终端用户端点，不操作内部 team/user。"""

import asyncio
import re
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal, Self

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from gw_contracts.downstream import IDENTIFIER_PATTERN, CustomerIdentifier
from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError

PREFIX = "/management/v1/customer_"
GROUPS = PREFIX + "organization_budget_groups"
INCREASES = PREFIX + "budget_increase_requests"
Entity = Literal["organization", "team", "member", "legacy"]
PATHS = {
    "organization": PREFIX + "organizations",
    "team": PREFIX + "teams",
    "member": PREFIX + "members",
    "legacy": "/customer",
}
IDS = {
    "organization": "customer_org_id",
    "team": "customer_team_id",
    "member": "customer_member_id",
    "legacy": "end_user_id",
}
Note = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Duration = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,5}(s|m|h|d|w|mo)$")]


class CustomerWindow(BaseModel):
    budget_duration: Duration
    max_budget: Amount


class CustomerBudget(BaseModel):
    max_budget: Amount | None = None
    soft_budget: Amount | None = None
    budget_duration: Duration | None = None
    allowed_models: list[str] | None = None
    rpm_limit: int | None = Field(default=None, ge=0)
    tpm_limit: int | None = Field(default=None, ge=0)
    model_rpm_limit: dict[str, Annotated[int, Field(ge=0)]] | None = None
    model_tpm_limit: dict[str, Annotated[int, Field(ge=0)]] | None = None
    budget_limits: list[CustomerWindow] | None = None
    cap_policy: Literal["pause_until_reset", "pause_allow_increase"] | None = None


class CustomerTemplate(CustomerBudget):
    name: str = Field(min_length=1, max_length=256, pattern=r"\S")
    budget_id: CustomerIdentifier | None = None


class CustomerTemplates(BaseModel):
    default_budget_template_id: str | None = None
    default_budgets: list[CustomerTemplate] = []
    budget_groups_revision: str


class TemplateChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    org_id: CustomerIdentifier | None = None
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    default_budgets: list[CustomerTemplate]
    default_budget_template: str | None
    note: Note


class CustomerUsageWindow(BaseModel):
    budget_duration: str | None = None
    max_budget: float
    spend: float | None = None
    reset_at: datetime | None = None


class CustomerNode(BaseModel):
    id: str
    alias: str | None = None
    parent_org_id: str | None = None
    parent_team_ids: list[str] = []
    spend: float = 0
    budget_id: str | None = None
    budget: CustomerBudget | None = None
    effective_budget: CustomerBudget | None = None
    budget_override: CustomerBudget | None = None
    budget_override_expires_at: datetime | None = None
    budget_reset_at: datetime | None = None
    budget_usage: list[CustomerUsageWindow] | None = None
    templates: CustomerTemplates | None = None
    blocked: bool = False


class CustomerLimits(BaseModel):
    limits_apply: bool
    organization_limit: int
    teams_per_organization_limit: int
    members_per_team_limit: int
    organization_count: int
    any_limit_reached: bool


class CustomerDirectory(BaseModel):
    limits: CustomerLimits
    organizations: list[CustomerNode]
    teams: list[CustomerNode]
    members: list[CustomerNode]
    templates: CustomerTemplates


class CustomerChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Entity
    action: Literal["create", "update", "delete"]
    id: CustomerIdentifier
    alias: str | None = Field(default=None, max_length=256)
    parent_org_id: CustomerIdentifier | None = None
    parent_team_ids: list[CustomerIdentifier] | None = Field(default=None, min_length=1)
    budget_id: CustomerIdentifier | None = None
    budget: CustomerBudget | None = None
    budget_override: CustomerBudget | None = None
    budget_override_expires_at: AwareDatetime | None = None
    blocked: bool | None = None
    note: Note

    @model_validator(mode="after")
    def validate_change(self) -> Self:
        fields = self.model_fields_set - {"kind", "id", "action", "note"}
        allowed = {"alias", "budget"}
        if self.kind in {"organization", "member"}:
            allowed.add("budget_id")
        if self.kind in {"member", "team"}:
            allowed.update({"budget_override", "budget_override_expires_at"})
            if self.action == "create":
                allowed.add("parent_org_id")
                if not self.parent_org_id:
                    raise ValueError("请选择所属组织")
        if self.kind == "member":
            allowed.add("parent_team_ids")
            if self.action == "create" and not self.parent_team_ids:
                raise ValueError("请选择所属团队")
        if self.kind == "legacy":
            allowed.add("blocked")
            if self.budget and self.budget.model_fields_set - {"max_budget"}:
                raise ValueError("旧版仅接受硬预算")
        if self.action == "delete":
            allowed.clear()
        if fields - allowed or (self.budget and self.budget_id):
            raise ValueError("不支持的字段或预算冲突")
        if (
            self.kind == "organization"
            and self.alias is not None
            and not re.fullmatch(IDENTIFIER_PATTERN, self.alias)
        ):
            raise ValueError("组织别名用于请求头，请使用英文、数字或 ._@:+-")
        if self.budget_override and (
            not self.budget_override_expires_at
            or self.budget_override_expires_at <= datetime.now(UTC)
        ):
            raise ValueError("请设置未来的覆盖截止时间")
        if self.budget_override_expires_at and not self.budget_override:
            raise ValueError("缺少覆盖预算")
        if (
            self.budget
            and self.budget.soft_budget is not None
            and self.budget.max_budget is not None
            and self.budget.soft_budget > self.budget.max_budget
        ):
            raise ValueError("预警金额不能高于硬预算")
        return self


class CustomerMetrics(BaseModel):
    spend: float
    api_requests: int
    successful_requests: int
    failed_requests: int
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    customer_margin_spend: float = 0


class CustomerDay(BaseModel):
    date: date
    metrics: CustomerMetrics


class CustomerIncrease(BaseModel):
    request_id: str
    customer_member_id: str
    requested_max_budget: float
    expires_at: datetime | None
    reason: str | None
    status: Literal["pending_review", "approved", "rejected"]
    submitted_at: datetime
    review_notes: str | None


class IncreaseChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["request", "approve", "reject"]
    id: CustomerIdentifier
    requested_max_budget: Amount | None = None
    expires_at: AwareDatetime | None = None
    note: Note


class IncreaseQueue(BaseModel):
    requests: list[CustomerIncrease]
    total: int


def _node(kind: Entity, row: dict[str, Any]) -> CustomerNode:
    if kind == "legacy":
        budget = row.get("litellm_budget_table")
        return CustomerNode(
            id=row["user_id"],
            alias=row.get("alias"),
            spend=row["spend"],
            blocked=row["blocked"],
            budget=CustomerBudget(max_budget=budget.get("max_budget")) if budget else None,
        )
    return CustomerNode.model_validate(
        {**row, "id": row[IDS[kind]], "templates": row if kind == "organization" else None}
    )


class CustomerAdmin:
    """所有路径及字段在这里封闭映射。响应逐字段投影，丢弃 key 明细和原生内部链接。"""

    def __init__(self, admin: LiteLLMAdmin):
        self.admin = admin

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            return await self.admin._call(method, path, **kwargs)
        except LiteLLMAdminError as exc:
            messages = {
                400: "客户参数无效，请检查标识和预算",
                403: "客户容量已满或代理拒绝管理请求，请核对容量和代理权限",
                404: "客户记录或管理接口不存在，请刷新并检查代理版本",
                409: "标识重复、记录仍被引用或版本已变更，请刷新后重试",
                422: "预算、团队归属或提额条件不符合要求",
                429: "操作过于频繁，请稍后重试",
            }
            if exc.status in messages:
                raise HTTPException(exc.status, messages[exc.status]) from None
            raise HTTPException(502, "客户管理服务暂不可用，变更可能已生效，请先刷新核对") from None
        except ValueError:
            raise HTTPException(502, "客户管理服务响应格式异常") from None

    async def _list(self, kind: Entity) -> list[CustomerNode]:
        # 原生每页最多 100。开源版仍有 125 名成员，必须读完所有页。
        page = 1
        nodes: list[CustomerNode] = []
        while True:
            rows = await self._call("GET", PATHS[kind], params={"page_size": 100, "page": page})
            nodes.extend(_node(kind, row) for row in rows["data"])
            if page >= rows["meta"]["total_pages"]:
                return nodes
            page += 1

    async def directory(self) -> CustomerDirectory:
        try:
            limits, groups, orgs, teams, members = await asyncio.gather(
                self._call("GET", PREFIX + "portal/limits"),
                self._call("GET", GROUPS),
                self._list("organization"),
                self._list("team"),
                self._list("member"),
            )
            return CustomerDirectory(
                limits=limits, organizations=orgs, teams=teams, members=members, templates=groups
            )
        except (KeyError, TypeError, ValidationError):
            raise HTTPException(502, "客户目录结构异常，请检查代理版本") from None

    async def legacy(self, page: int, search: str) -> list[CustomerNode]:
        rows = await self._call(
            "GET", "/customer/list", params={"page_size": 50, "page": page, "search": search}
        )
        return [_node("legacy", row) for row in rows]

    async def change(self, change: CustomerChange) -> None:
        kind = change.kind
        data = change.model_dump(
            mode="json", exclude={"kind", "id", "action", "note"}, exclude_unset=True
        )
        base = PATHS[kind]
        if kind == "legacy":
            if change.action == "delete":
                await self._call("POST", "/customer/delete", json={"user_ids": [change.id]})
                return
            if "budget" in data:
                data["max_budget"] = (data.pop("budget") or {}).get("max_budget")
            endpoint = "new" if change.action == "create" else "update"
            await self._call("POST", f"/customer/{endpoint}", json={"user_id": change.id, **data})
        elif change.action == "delete":
            await self._call("DELETE", f"{base}/{change.id}")
        elif change.action == "create":
            await self._call("POST", base, json={IDS[kind]: change.id, **data})
        else:
            await self._call("PATCH", f"{base}/{change.id}", json=data)

    async def templates(self, body: TemplateChange) -> None:
        path = f"{PATHS['organization']}/{body.org_id}/default_budgets" if body.org_id else GROUPS
        await self._call(
            "PATCH",
            path,
            json=body.model_dump(mode="json", exclude_unset=True, exclude={"org_id", "note"}),
        )

    async def usage(
        self, kind: Entity, entity_id: str, start: date, end: date, model: str
    ) -> list[CustomerDay]:
        if not 0 <= (end - start).days < 90:
            raise HTTPException(422, "请选择 1 至 90 天的有效日期范围")
        params: dict[str, Any] = {
            IDS[kind] + "s": entity_id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "page_size": 100,
        }
        if model:
            params["model"] = model
        result = await self._call("GET", PATHS[kind] + "/daily/activity", params=params)
        return [CustomerDay.model_validate(row) for row in result["results"]]

    async def queue(self, page: int) -> IncreaseQueue:
        result = await self._call("GET", INCREASES, params={"page": page, "page_size": 50})
        return IncreaseQueue(requests=result["data"], total=result["meta"]["total_count"])

    async def increase(self, body: IncreaseChange) -> None:
        if body.action == "request":
            if (
                body.requested_max_budget is None
                or not body.expires_at
                or body.expires_at <= datetime.now(UTC)
            ):
                raise HTTPException(422, "请输入提额后的预算和未来的截止时间")
            await self._call(
                "POST",
                INCREASES,
                json={
                    "customer_member_id": body.id,
                    "requested_max_budget": body.requested_max_budget,
                    "expires_at": body.expires_at.isoformat(),
                    "reason": body.note,
                },
            )
        else:
            await self._call(
                "PUT",
                f"{INCREASES}/{body.id}/{body.action}",
                json={"review_notes": body.note} if body.action == "reject" else None,
            )
