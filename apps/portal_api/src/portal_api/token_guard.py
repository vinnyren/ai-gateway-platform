"""令牌影响核查与值班通知，与门户审计使用同一业务事务。"""

import asyncio
from datetime import datetime
from uuid import UUID

from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import token_activity, valkey
from portal_api.settings import Settings


async def activity(
    cfg: Settings, token: UUID, *, stop: bool = False, until: datetime | None = None
) -> int | None:
    try:
        async with (
            asyncio.timeout(1),
            valkey.connect(cfg.gateway_valkey_url or cfg.valkey_url) as cache,
        ):
            return await token_activity.observe(cache, token, stop=stop, until=until)
    except (TimeoutError, RedisError, OSError, ValueError):
        # 不用遥测故障阻止权威管理端撤销。未知状态必须独立提示。
        return None


async def contain(
    session: AsyncSession,
    cfg: Settings,
    token: UUID,
    action: str,
    *,
    emergency: bool = False,
    until: datetime | None = None,
) -> int | None:
    count = await activity(cfg, token, stop=until is None, until=until)
    if count or emergency or count is None:
        impact = "在途未知，需核对网关同步" if count is None else f"在途 {count} 次"
        severity = "P1" if emergency or count else "P2"
        await session.execute(
            text("SELECT dispatch_duty('token', :event, :level, :summary)"),
            dict(
                event=f"{action}:{token}",
                level=severity,
                summary=f"{action} · 令牌尾号 {str(token)[-4:]} · {impact}。"
                "请按 F11 检查调用与权限复核记录。",
            ),
        )
    return count
