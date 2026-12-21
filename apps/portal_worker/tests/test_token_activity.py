import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import redis.asyncio as redis

from gw_contracts import token_activity
from gw_contracts.valkey import connect


async def test_revocation_and_rotation_shared_by_replicas(valkey: redis.Redis) -> None:
    old, new = uuid.uuid4(), uuid.uuid4()
    async with connect(
        os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")
    ) as peer:
        try:
            assert await token_activity.begin(valkey, old, "stream")
            assert await token_activity.begin(peer, old, "stream")
            assert await token_activity.observe(peer, old, stop=True) == 1
            for client in [peer, valkey]:
                assert not await token_activity.begin(client, old, "late")
                assert await token_activity.begin(client, new, "replacement")
            await token_activity.finish(valkey, old, "stream")
            assert (
                await token_activity.observe(
                    peer, old, until=datetime.now(UTC) + timedelta(hours=1)
                )
                == 0
            )
            assert not await token_activity.begin(valkey, old, "revive")
            seconds, us = await valkey.time()
            until = datetime.fromtimestamp(seconds + us / 1e6, UTC) + timedelta(milliseconds=500)
            assert await token_activity.observe(peer, new, until=until) == 1
            assert await token_activity.begin(valkey, new, "in-grace")
            await asyncio.sleep(0.55)
            assert not await token_activity.begin(peer, new, "expired")
            assert not await token_activity.begin(valkey, new, "expired")
            assert await token_activity.observe(peer, new) == 2
        finally:
            for uid in (old, new):
                await peer.delete(*token_activity.keys(uid))
