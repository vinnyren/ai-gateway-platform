import uuid

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.lens_guard import GUARDS, LensGuard, LensRules, publish_guard
from portal_worker.moderation_sink import sync_guards


async def test_latest_guard_and_stale_projection(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    model = "worker-" + uuid.uuid4().hex
    try:
        v1 = LensGuard(model=model, version=1, rules=LensRules(paused=True))
        v2 = LensGuard(model=model, version=2, rules=LensRules())
        async with portal_db.begin() as conn:
            for guard in (v1, v2):
                target = uuid.uuid4()
                await conn.execute(
                    text("""
                    INSERT INTO approval(id,type,target_type,target_id,payload,reason,status,
                        maker,checker)
                    VALUES(:id,'lens_guard','lens_guard',:model,'{}','审核','approved',
                        'alice','bob')
                """),
                    {"id": target, "model": model},
                )
                await conn.execute(
                    text("""
                    INSERT INTO lens_guard(model,version,rules,approval_id)
                    VALUES(:model,:v,CAST(:rules AS jsonb),:id)
                """),
                    {
                        "model": model,
                        "v": guard.version,
                        "rules": guard.rules.model_dump_json(),
                        "id": target,
                    },
                )
        assert await sync_guards(portal_db, valkey) == 1
        assert await sync_guards(portal_db, valkey) == 0
        assert not await publish_guard(valkey, v1)
        assert LensGuard.model_validate_json(await valkey.hget(GUARDS, model) or b"") == v2
        await valkey.hset(GUARDS, model, b"invalid")
        assert await sync_guards(portal_db, valkey) == 1
        await valkey.hdel(GUARDS, model)
        assert await sync_guards(portal_db, valkey) == 1
    finally:
        await valkey.hdel(GUARDS, model)
