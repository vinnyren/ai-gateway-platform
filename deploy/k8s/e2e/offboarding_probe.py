"""离职断权端到端（方案 5.10），在门户 API 的 Pod 内执行（读取 Pod 的 PORTAL_* 环境变量）。

python - setup <keycloak 基址> <管理员用户名> <管理员口令>  < offboarding_probe.py
    在 staff realm 建一个员工账号，在门户建部门、员工（idp_subject = Keycloak 用户 id）
    并在 LiteLLM 签发一个真实 key，确认 key 可用后在 Keycloak 禁用该账号。输出「员工 id key」
    （key 是 e2e 临时环境里的测试 key）。
python - check <员工 id> <key>  < offboarding_probe.py
    （sync-staff 任务跑完后）员工已停用、令牌已吊销、key 调用被拒且已从 LiteLLM 删除、审计有记录。
"""

import asyncio
import secrets
import sys
import uuid

import httpx
from sqlalchemy import select

from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api.db import make_engine, make_sessionmaker
from portal_api.models import (
    ApiToken,
    AuditLog,
    Department,
    Employee,
    EmployeeStatus,
    TokenStatus,
)
from portal_api.projection import issue_key, project_department, team_id_for
from portal_api.settings import Settings


def fail(message: str) -> None:
    raise SystemExit(f"FAIL: {message}")


def keycloak_user(base: str, admin_user: str, admin_password: str) -> str:
    with httpx.Client(base_url=base.rstrip("/"), timeout=30) as http:
        r = http.post(
            "/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": admin_user,
                "password": admin_password,
            },
        )
        r.raise_for_status()
        headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
        username = f"e2e-leaver-{secrets.token_hex(4)}"
        r = http.post(
            "/admin/realms/staff/users",
            headers=headers,
            json={"username": username, "enabled": True, "email": f"{username}@e2e.local"},
        )
        if r.status_code != 201:
            fail(f"建 Keycloak 账号失败：{r.status_code} {r.text}")
        user_id = r.headers["location"].rstrip("/").rsplit("/", 1)[1]
        return user_id


def disable_keycloak_user(base: str, admin_user: str, admin_password: str, user_id: str) -> None:
    with httpx.Client(base_url=base.rstrip("/"), timeout=30) as http:
        r = http.post(
            "/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": admin_user,
                "password": admin_password,
            },
        )
        r.raise_for_status()
        r = http.put(
            f"/admin/realms/staff/users/{user_id}",
            headers={"Authorization": f"Bearer {r.json()['access_token']}"},
            json={"enabled": False},
        )
        if r.status_code != 204:
            fail(f"禁用 Keycloak 账号失败：{r.status_code} {r.text}")


def chat(settings: Settings, key: str) -> int:
    r = httpx.post(
        f"{settings.litellm_base_url}/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "mock-chat", "messages": [{"role": "user", "content": "offboarding"}]},
        timeout=30,
    )
    return r.status_code


async def setup(base: str, admin_user: str, admin_password: str) -> None:
    settings = Settings()
    user_id = keycloak_user(base, admin_user, admin_password)
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        async with sessionmaker() as session, session.begin():
            department = Department(id=uuid.uuid4(), name=f"e2e-离职-{secrets.token_hex(3)}")
            department.litellm_team_id = team_id_for(department.id)
            employee = Employee(
                id=uuid.uuid4(),
                department_id=department.id,
                idp_subject=user_id,
                display_name="E2E 离职员工",
            )
            token = ApiToken(
                id=uuid.uuid4(),
                department_id=department.id,
                employee_id=employee.id,
                alias="leaver-key",
                models=["mock-chat"],
                status=TokenStatus.PENDING,
            )
            session.add(department)
            await session.flush()
            session.add(employee)
            await session.flush()
            session.add(token)
        await project_department(litellm, department)
        issued = await issue_key(litellm, token)
        async with sessionmaker() as session, session.begin():
            locked = await session.get(ApiToken, token.id, with_for_update=True)
            assert locked is not None
            locked.status = TokenStatus.ACTIVE
            locked.litellm_key_hash = issued.key_hash
    finally:
        await litellm.aclose()
        await engine.dispose()
    code = chat(settings, issued.plaintext)
    if code != 200:
        fail(f"离职前 key 不可用：{code}")
    disable_keycloak_user(base, admin_user, admin_password, user_id)
    print(employee.id, issued.plaintext)


async def check(employee_id: str, key: str) -> None:
    settings = Settings()
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        async with sessionmaker() as session:
            employee = await session.get(Employee, uuid.UUID(employee_id))
            if employee is None or employee.status != EmployeeStatus.DISABLED:
                fail("员工未被停用")
            tokens = list(
                await session.scalars(select(ApiToken).where(ApiToken.employee_id == employee.id))
            )
            if not tokens or any(t.status != TokenStatus.REVOKED for t in tokens):
                fail(f"令牌未全部吊销：{[t.status for t in tokens]}")
            actions = set(
                await session.scalars(
                    select(AuditLog.action).where(AuditLog.actor == "system:offboarding")
                )
            )
            if not {"employee.offboard", "token.revoke"} <= actions:
                fail(f"缺少离职审计：{actions}")
        for token in tokens:
            if await litellm.find_key_hash(str(token.id)):
                fail(f"LiteLLM 中仍有令牌 {token.id} 的 key")
        code = chat(settings, key)
        if code not in (401, 403):
            fail(f"离职后 key 仍可调用：{code}")
    finally:
        await litellm.aclose()
        await engine.dispose()
    print("ok: 员工已停用，令牌已吊销且 LiteLLM 中 key 已删除，审计已记录")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["setup", base, user, password]:
            asyncio.run(setup(base, user, password))
        case ["check", employee_id, key]:
            asyncio.run(check(employee_id, key))
        case _:
            raise SystemExit(__doc__)
