"""审计链尾锚定端到端（方案 5.11），在门户 API 的 Pod 内执行（读取 Pod 的 PORTAL_* 环境变量）。

    python - < audit_anchor_probe.py

anchor-audit 任务跑完后：锚点存在、与审计链对得上；锚点对象在锁定期内删不掉。
"""

import asyncio

from portal_api.audit_anchor import anchor_store, check_anchors
from portal_api.db import make_engine, make_sessionmaker
from portal_api.settings import Settings


async def main() -> None:
    settings = Settings()
    store = anchor_store(settings)
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            result = await check_anchors(session, store)
    finally:
        await engine.dispose()
    if not result.ok or result.latest is None:
        raise SystemExit(f"FAIL: 锚点校验不通过：checked={result.checked} {result.problems}")
    key = store.root + result.latest.key
    version = (await store.versions())[result.latest.key][0]
    retention = store.client.get_object_retention(Bucket=store.bucket, Key=key, VersionId=version)
    if retention["Retention"]["Mode"] != "COMPLIANCE":
        raise SystemExit(f"FAIL: 锚点未锁定：{retention}")
    try:
        store.client.delete_object(Bucket=store.bucket, Key=key, VersionId=version)
    except store.client.exceptions.ClientError as exc:
        if "AccessDenied" not in str(exc):
            raise
    else:
        raise SystemExit("FAIL: 锁定期内的锚点被删除")
    print(
        f"ok: 锚点 {result.latest.key}（链尾 id {result.latest.tail_id}）与审计链一致，"
        f"COMPLIANCE 锁定至 {retention['Retention']['RetainUntilDate']}，删除被拒"
    )


asyncio.run(main())
