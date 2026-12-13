"""平台级可调整数参数（platform_setting 表）：读取带默认值，修改入审计。"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit
from portal_api.models import PlatformSetting


async def get_int(session: AsyncSession, name: str, default: int) -> int:
    setting = await session.get(PlatformSetting, name)
    return setting.value if setting else default


async def set_int(
    session: AsyncSession, actor: audit.Actor, name: str, value: int, default: int, note: str
) -> int:
    setting = await session.get(PlatformSetting, name, with_for_update=True)
    before = {"value": setting.value if setting else default}
    if setting is None:
        session.add(PlatformSetting(name=name, value=value, updated_by=actor.subject))
    else:
        setting.value = value
        setting.updated_by = actor.subject
        setting.updated_at = datetime.now(UTC)
    await session.flush()
    await audit.append(
        session,
        actor,
        "platform_setting.set",
        "platform_setting",
        name,
        before=before,
        after={"value": value},
        note=note,
    )
    return value
