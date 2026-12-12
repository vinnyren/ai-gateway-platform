"""门户维护任务（由 K8s CronJob 周期执行）：

    python -m portal_api.maintenance reconcile
    python -m portal_api.maintenance shred-content

reconcile：
- 收尾超时仍为 pending 的令牌（删除 LiteLLM 中的孤儿 key，标记 failed）
- 重放停在 approved 的审批单（把已生效的门户变更再投影到 LiteLLM）

shred-content（每日执行）：留存期满的调用内容先销毁数据密钥，再删除对象（方案 5.13）。

都幂等，可安全重复执行。portal_worker 按分层约束不能依赖 portal_api，
待持久化模型抽成共享包后再迁入 worker。
"""

import argparse
import asyncio
import logging
import sys

from gw_contracts.content_archive import ObjectStore
from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api.approvals import reapply_approved
from portal_api.budget import DEPARTMENT_BUDGET  # noqa: F401  注册审批类型
from portal_api.content import shred_expired
from portal_api.db import make_engine, make_sessionmaker
from portal_api.projection import reconcile_pending_tokens
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.maintenance")


async def reconcile(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        tokens = await reconcile_pending_tokens(sessionmaker, litellm)
        applied, still_failing = await reapply_approved(sessionmaker, litellm)
    finally:
        await litellm.aclose()
        await engine.dispose()
    logger.info(
        "reconcile done: tokens_failed=%d approvals_applied=%d approvals_still_failing=%d",
        tokens,
        applied,
        still_failing,
    )
    # 仍有失败时以非零退出，让 CronJob 告警
    return 1 if still_failing else 0


async def shred_content(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    objects = ObjectStore.create(
        settings.s3_endpoint,
        settings.s3_bucket,
        settings.s3_access_key,
        settings.s3_secret_key.get_secret_value(),
        settings.s3_region,
    )
    try:
        report = await shred_expired(
            make_sessionmaker(engine), objects, months=settings.content_retention_months
        )
    finally:
        await engine.dispose()
    logger.info(
        "shred-content done: keys_destroyed=%d days_purged=%d objects_deleted=%d",
        report.destroyed,
        report.purged_days,
        report.purged_objects,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portal_api.maintenance")
    parser.add_argument("task", choices=["reconcile", "shred-content"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.task == "shred-content":
        return asyncio.run(shred_content(Settings()))
    return asyncio.run(reconcile(Settings()))


if __name__ == "__main__":
    sys.exit(main())
