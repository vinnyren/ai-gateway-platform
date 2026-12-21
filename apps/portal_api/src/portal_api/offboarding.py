"""离职断权（方案 5.10）：Keycloak 中被禁用或删除的员工 → 门户停用员工、吊销其全部令牌 → 审计。

由 `python -m portal_api.maintenance sync-staff` 每小时执行。门户员工的 idp_subject 就是
staff realm 的用户 id（OIDC sub）。目录读取用 staff realm 内的服务账号客户端
（client credentials，只授予 realm-management 的 view-users），只读不写。

判定规则：
- 用户列表里 enabled=false → 已禁用
- 列表里没有的，再按 id 单独查一次，404 才算已删除；其他错误整次失败、不做任何停用，
  防止目录暂时不可用或分页异常时误伤全员
吊销与签发接口的处理一致：先删 LiteLLM 中的 key，成功后再改门户状态，失败时该员工整体回滚，
下次运行重试。员工在 Keycloak 重新启用后不会自动恢复，由管理员在门户重新开通。
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import audit, token_guard
from portal_api.models import (
    ApiToken,
    Employee,
    EmployeeStatus,
    PortalSession,
    StaffAccount,
    TokenStatus,
)
from portal_api.projection import token_snapshot
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.offboarding")

SYSTEM_ACTOR = audit.Actor(subject="system:offboarding", realm="system")


class DirectoryError(Exception):
    """目录读取失败：本次不做任何停用。"""


class StaffDirectory(Protocol):
    async def gone(self, subjects: list[str]) -> dict[str, str]:
        """返回 subjects 中已离职者 → 原因（disabled / deleted）。读取失败抛 DirectoryError。"""
        ...


class KeycloakDirectory:
    PAGE = 500

    def __init__(
        self, client: httpx.AsyncClient, realm: str, client_id: str, client_secret: str
    ) -> None:
        """client 需已设置 base_url（Keycloak 根地址，不含 /realms）。"""
        self._client = client
        self._realm = realm
        self._client_id = client_id
        self._client_secret = client_secret

    @classmethod
    def create(
        cls, base_url: str, realm: str, client_id: str, client_secret: str, timeout: float = 15.0
    ) -> "KeycloakDirectory":
        return cls(
            httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout),
            realm,
            client_id,
            client_secret,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _token(self) -> str:
        r = await self._request(
            "POST",
            f"/realms/{self._realm}/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        if r.status_code != 200:
            raise DirectoryError(f"token endpoint {r.status_code}: {r.text[:200]}")
        return str(r.json()["access_token"])

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise DirectoryError(f"{type(exc).__name__}: {exc}") from exc

    async def employee(self, subject: str) -> dict[str, Any]:
        from urllib.parse import quote

        r = await self._request(
            "GET",
            f"/admin/realms/{self._realm}/users/{quote(subject, safe='')}",
            headers={"Authorization": f"Bearer {await self._token()}"},
        )
        if r.status_code != 200:
            raise DirectoryError("目录身份不存在或读取失败")
        row = r.json()
        if (
            not isinstance(row, dict)
            or row.get("id") != subject
            or type(row.get("enabled")) is not bool
        ):
            raise DirectoryError("目录缺少明确的账号状态")
        return row

    async def gone(self, subjects: list[str]) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {await self._token()}"}
        users_path = f"/admin/realms/{self._realm}/users"
        enabled: dict[str, bool] = {}
        first = 0
        while True:
            r = await self._request(
                "GET",
                users_path,
                headers=headers,
                params={"briefRepresentation": "true", "first": first, "max": self.PAGE},
            )
            if r.status_code != 200:
                raise DirectoryError(f"list users {r.status_code}: {r.text[:200]}")
            page = r.json()
            if not isinstance(page, list):
                raise DirectoryError("目录列表无效")
            for u in page:
                if not isinstance(u, dict) or not u.get("id") or type(u.get("enabled")) is not bool:
                    raise DirectoryError("目录账号缺少明确的在职状态，已中止同步")
                if str(u["id"]) in enabled:
                    raise DirectoryError("目录分页包含重复账号，已中止同步")
                enabled[str(u["id"])] = u["enabled"]
            if len(page) < self.PAGE:
                break
            first += self.PAGE
        result: dict[str, str] = {}
        for subject in subjects:
            if subject in enabled:
                if not enabled[subject]:
                    result[subject] = "disabled"
                continue
            # 不在列表里：单独确认，只有明确 404 才算删除
            r = await self._request("GET", f"{users_path}/{subject}", headers=headers)
            if r.status_code == 404:
                result[subject] = "deleted"
            elif r.status_code == 200:
                row = r.json()
                if (
                    not isinstance(row, dict)
                    or row.get("id") != subject
                    or type(row.get("enabled")) is not bool
                ):
                    raise DirectoryError("核对身份或在职状态失败，已中止同步")
                if not row["enabled"]:
                    result[subject] = "disabled"
            else:
                raise DirectoryError(f"get user {r.status_code}: {r.text[:200]}")
        return result


@dataclass
class SyncReport:
    checked: int = 0
    offboarded: list[uuid.UUID] = field(default_factory=list)
    tokens_revoked: int = 0
    failed: list[uuid.UUID] = field(default_factory=list)


def _employee_state(employee: Employee) -> dict[str, object]:
    return {
        "department_id": employee.department_id,
        "idp_subject": employee.idp_subject,
        "status": employee.status,
    }


async def revoke_all_tokens(
    session: AsyncSession,
    litellm: LiteLLMAdmin,
    actor: audit.Actor,
    owner: ColumnElement[bool],
    *,
    note: str,
    settings: Settings | None = None,
) -> list[ApiToken]:
    """在调用方事务内吊销某归属的全部有效令牌（含签发中的），逐条入审计，返回被吊销的令牌。

    调用方须已持归属主体（员工 / 成员）的排他行锁：签发方对同一行加共享锁后才落 pending，
    所以这里查到的就是全部令牌，之后也不会再冒出新的（见 token_issue）。
    网关调用失败时抛 LiteLLMAdminError，调用方回滚，门户状态不变。
    """
    tokens = (
        await session.scalars(
            select(ApiToken)
            .where(owner, ApiToken.status.in_([TokenStatus.ACTIVE, TokenStatus.PENDING]))
            .order_by(ApiToken.created_at)
            .with_for_update()
        )
    ).all()
    now = datetime.now(UTC)
    for token in tokens:
        before = token_snapshot(token)
        hashes = [token.litellm_key_hash] if token.litellm_key_hash else []
        if token.status == TokenStatus.PENDING:
            # 签发可能正在进行：删掉已在 LiteLLM 生成的 key；签发回写看到非 pending 会自行删除新 key
            orphan = await litellm.find_key_hash(str(token.id))
            if orphan:
                hashes.append(orphan)
        await litellm.delete_keys(hashes)
        token.status = TokenStatus.REVOKED
        token.revoked_at = now
        live = (
            await token_guard.contain(session, settings, token.id, "人员与组织断权")
            if settings
            else None
        )
        await audit.append(
            session,
            actor,
            "token.revoke",
            "api_token",
            str(token.id),
            before=before,
            after={**token_snapshot(token), "in_flight": live},
            note=note,
        )
    return list(tokens)


async def offboard_employee(
    session: AsyncSession,
    litellm: LiteLLMAdmin,
    employee_id: uuid.UUID,
    reason: str,
    settings: Settings | None = None,
) -> int | None:
    """在调用方事务内停用员工并吊销其全部令牌，返回吊销的令牌数；员工已不是在职状态时返回 None。"""
    employee = await session.get(
        Employee, employee_id, with_for_update=True, populate_existing=True
    )
    if employee is None or employee.status != EmployeeStatus.ACTIVE:
        return None
    # 离职人可能从未打开 /me，仍须挡住尚在有效期内的 IdP 角色和自定义角色。
    # 与 register_login 共享唯一键；失败时随撤销事务整体回滚。
    await session.execute(
        insert(StaffAccount)
        .values(idp_subject=employee.idp_subject, disabled=True)
        .on_conflict_do_update(index_elements=[StaffAccount.idp_subject], set_={"disabled": True})
    )
    await session.execute(
        update(PortalSession)
        .where(
            PortalSession.realm == "staff",
            PortalSession.subject == employee.idp_subject,
            ~PortalSession.revoked,
        )
        .values(revoked=True, trusted=False)
    )
    tokens = await revoke_all_tokens(
        session,
        litellm,
        SYSTEM_ACTOR,
        ApiToken.employee_id == employee_id,
        settings=settings,
        note=f"offboarding: idp user {reason}",
    )
    before = _employee_state(employee)
    employee.status = EmployeeStatus.DISABLED
    await audit.append(
        session,
        SYSTEM_ACTOR,
        "employee.offboard",
        "employee",
        str(employee.id),
        before=before,
        after={**_employee_state(employee), "account_disabled": True},
        note=f"idp user {reason}; tokens revoked: {len(tokens)}",
    )
    return len(tokens)


async def sync_staff(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: LiteLLMAdmin,
    directory: StaffDirectory,
    settings: Settings | None = None,
) -> SyncReport:
    async with sessionmaker() as session:
        active = (
            await session.execute(
                select(Employee.id, Employee.idp_subject).where(
                    Employee.status == EmployeeStatus.ACTIVE
                )
            )
        ).all()
    report = SyncReport(checked=len(active))
    # 没有在职员工时也查一次目录：顺带校验服务账号与连通性，配置错误能及时告警
    gone = await directory.gone([subject for _, subject in active])
    for employee_id, subject in active:
        reason = gone.get(subject)
        if reason is None:
            continue
        try:
            async with sessionmaker() as session, session.begin():
                revoked = await offboard_employee(session, litellm, employee_id, reason, settings)
        except LiteLLMAdminError as exc:
            logger.error("offboarding employee %s failed: %s", employee_id, exc)
            async with sessionmaker() as session, session.begin():
                await audit.append(
                    session,
                    SYSTEM_ACTOR,
                    "employee.offboard_failed",
                    "employee",
                    str(employee_id),
                    after={"reason": reason, "gateway_status": exc.status},
                )
            report.failed.append(employee_id)
            continue
        if revoked is None:
            continue
        logger.warning(
            "offboarded employee %s (idp user %s): %d tokens revoked", employee_id, reason, revoked
        )
        report.offboarded.append(employee_id)
        report.tokens_revoked += revoked
    return report
