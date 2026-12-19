"""门户和 worker 从同一不可变版本表下发，网关按入口模型精确匹配。"""

import redis.asyncio as redis
from pydantic import BaseModel, ConfigDict, Field

GUARDS = "gw:lens:guards"


class LensRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    output_tokens: int | None = Field(default=None, ge=1, le=8192)
    input_chars: int | None = Field(default=None, ge=1, le=8192)
    paused: bool = False


class LensGuard(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    model: str = Field(min_length=1, max_length=96)
    version: int = Field(ge=0)
    rules: LensRules


# 迟到的同步任务不能覆盖新版本。回滚一律生成递增版本。
_WRITE = """
local prev = redis.call('HGET', KEYS[1], ARGV[1])
if prev then
  local ok, guard = pcall(cjson.decode, prev)
  if ok and type(guard) == 'table' and type(guard.version) == 'number'
     and guard.version > tonumber(ARGV[2]) then return 0 end
end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[3])
return 1
"""


async def publish_guard(client: "redis.Redis", guard: LensGuard) -> bool:
    payload = guard.model_dump_json()
    await client.execute_command(  # type: ignore[no-untyped-call]
        "EVAL", _WRITE, 1, GUARDS, guard.model, str(guard.version), payload
    )
    return await client.hget(GUARDS, guard.model) in (payload, payload.encode())
