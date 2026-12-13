"""调用内容加密销毁演练（方案 5.13、ADR-0016）。

在门户 API 的 Pod 内执行（读取 Pod 的 PORTAL_* 环境变量）：

    python - < content_shred_drill.py

1. 新建演练部门（留存开启）与令牌，经 LiteLLM 发一次带标记的调用
2. 等 portal_worker 把内容加密写入对象存储，用当日数据密钥解开，确认内容可恢复
3. 执行 `shred-content --as-of <留存期满之后> --department <演练部门>`（与每日任务同一代码路径）
4. 确认：数据密钥已销毁（包裹密钥置空）、对象已删除、销毁前留下的密文再也无法解密、
   销毁与清理都入审计且带演练标注、其他部门的密钥未受影响
"""

import asyncio
import secrets
import sys
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import NoReturn

import httpx
from sqlalchemy import select

from gw_contracts.content_archive import (
    ContentKeyStore,
    KeyRing,
    ObjectStore,
    content_day,
    content_key,
    day_prefix,
    unseal,
)
from gw_contracts.events import PrincipalKind
from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api.db import make_engine, make_sessionmaker
from portal_api.models import ApiToken, AuditLog, Department, Employee, TokenStatus
from portal_api.projection import issue_key, project_department, team_id_for
from portal_api.settings import Settings


def fail(message: str) -> NoReturn:
    raise SystemExit(f"FAIL: {message}")


async def main() -> None:
    settings = Settings()
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    objects = ObjectStore.create(
        settings.s3_endpoint,
        settings.s3_bucket,
        settings.s3_access_key,
        settings.s3_secret_key.get_secret_value(),
        settings.s3_region,
    )
    keys = ContentKeyStore(engine, KeyRing.parse(settings.content_kek.get_secret_value()))
    marker = f"drill-{secrets.token_hex(8)}"
    try:
        # 1. 演练部门与令牌
        department = Department(id=uuid.uuid4(), name=f"e2e-销毁演练-{secrets.token_hex(3)}")
        department.litellm_team_id = team_id_for(department.id)
        employee = Employee(
            id=uuid.uuid4(),
            department_id=department.id,
            idp_subject=f"drill-{uuid.uuid4()}",
            display_name="演练",
        )
        token = ApiToken(
            id=uuid.uuid4(),
            department_id=department.id,
            employee_id=employee.id,
            alias="shred-drill",
            models=["mock-chat"],
            status=TokenStatus.PENDING,
        )
        async with sessionmaker() as session, session.begin():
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
        principal = str(department.id)
        day = content_day(datetime.now(UTC))
        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(
                f"{settings.litellm_base_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {issued.plaintext}"},
                json={"model": "mock-chat", "messages": [{"role": "user", "content": marker}]},
            )
        if r.status_code != 200:
            fail(f"演练调用失败：{r.status_code} {r.text[:300]}")

        # 2. 等内容落到对象存储并确认可解密
        prefix = day_prefix(PrincipalKind.DEPARTMENT, principal, day)
        found: list[str] = []
        deadline = time.monotonic() + 180
        while not found and time.monotonic() < deadline:
            found = await objects.keys(prefix)
            if not found:
                await asyncio.sleep(3)
        if not found:
            fail(f"180 秒内 {prefix} 下没有内容对象")
        blob = await objects.get(found[0])
        dek = await keys.data_key(PrincipalKind.DEPARTMENT, principal, day, create=False)
        if blob is None or dek is None:
            fail("内容对象或数据密钥缺失")
        record = unseal(dek, found[0], blob)
        if marker not in str(record.request):
            fail("解密出的内容不含演练标记")
        print(f"ok: 演练内容已加密留存（{len(found)} 个对象），可用当日数据密钥解密")
        del dek

        # 3. 执行加密销毁（与每日任务同一入口），日期设到留存期满之后
        # 销毁前记下其他主体仍有效的密钥，销毁后逐一确认未受影响
        live_others = select(content_key.c.principal_id, content_key.c.day).where(
            content_key.c.principal_id != principal, content_key.c.destroyed_at.is_(None)
        )
        async with sessionmaker() as session:
            before = set((await session.execute(live_others)).all())
        as_of = date.today() + timedelta(days=31 * (settings.content_retention_months + 1))
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "portal_api.maintenance",
            "shred-content",
            "--as-of",
            as_of.isoformat(),
            "--department",
            principal,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err_bytes = await asyncio.wait_for(proc.communicate(), timeout=300)
        err = err_bytes.decode()
        print(err.strip().splitlines()[-1] if err.strip() else "")
        if proc.returncode != 0:
            fail(f"shred-content 失败：{err[-1000:]}")

        # 4. 核对结果
        async with sessionmaker() as session:
            row = (
                await session.execute(
                    select(
                        content_key.c.wrapped_dek,
                        content_key.c.destroyed_at,
                        content_key.c.purged_at,
                    ).where(content_key.c.principal_id == principal, content_key.c.day == day)
                )
            ).first()
            if row is None or row.wrapped_dek is not None or row.destroyed_at is None:
                fail(f"数据密钥未销毁：{row}")
            if row.purged_at is None:
                fail("对象清理未完成")
            notes = (
                await session.scalars(
                    select(AuditLog.action).where(
                        AuditLog.resource_type == "content_key",
                        AuditLog.resource_id == prefix.rstrip("/"),
                        AuditLog.note.like("drill:%"),
                    )
                )
            ).all()
            if sorted(notes) != ["content_key.destroy", "content_key.purge"]:
                fail(f"审计记录不完整：{notes}")
            after = set((await session.execute(live_others)).all())
            if not before <= after:
                fail(f"演练误销毁了其他主体的密钥：{sorted(before - after)[:5]}")
        if await objects.keys(prefix):
            fail("销毁后对象仍在")
        if await keys.data_key(PrincipalKind.DEPARTMENT, principal, day, create=False):
            fail("销毁后仍能取到数据密钥")
        # 已销毁的日期不会重新生成密钥：此前截留的密文永远无法解密
        if await keys.data_key(PrincipalKind.DEPARTMENT, principal, day, create=True):
            fail("已销毁日期又生成了新密钥")
        print(
            "ok: 数据密钥已销毁、对象已删除，销毁前截留的密文无法再解密；"
            "销毁与清理均入审计（带演练标注），其他主体不受影响"
        )
    finally:
        await litellm.aclose()
        await engine.dispose()


asyncio.run(main())
