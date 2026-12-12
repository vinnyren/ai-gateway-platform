"""P0 PoC 探针钩子：只用于观察 LiteLLM 行为，不是产品代码。

每个钩子把观察到的内容追加到 $PROBE_LOG（JSON Lines）。
"""

import json
import os
import time
from typing import Any

from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

LOG = os.environ.get("PROBE_LOG", "/tmp/probe.jsonl")
_BG: set = set()


def _log(kind: str, **fields: Any) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": kind, "t": time.time(), **fields}, ensure_ascii=False, default=str) + "\n")


_SCRIPT = None


def _reserve():
    global _SCRIPT
    if _SCRIPT is None:
        from pathlib import Path

        import redis.asyncio as aredis

        client = aredis.Redis(connection_pool=aredis.BlockingConnectionPool.from_url("redis://localhost:6379/0", max_connections=50))
        _SCRIPT = client.register_script((Path(__file__).parent / "reserve.lua").read_text())
    return _SCRIPT


def _text(data: dict[str, Any]) -> str:
    return json.dumps(data.get("messages", []), ensure_ascii=False)


class ProbeHooks(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict: Any, cache: Any, data: dict[str, Any], call_type: str):
        t0 = time.perf_counter()
        _log(
            "pre_call",
            call_id=data.get("litellm_call_id"),
            key_metadata=getattr(user_api_key_dict, "metadata", None),
            team_id=getattr(user_api_key_dict, "team_id", None),
            team_metadata=getattr(user_api_key_dict, "team_metadata", None),
            user_id=getattr(user_api_key_dict, "user_id", None),
            data_keys=sorted(data.keys()),
        )
        text = _text(data)
        if "DENY402" in text:
            raise HTTPException(
                status_code=402,
                detail={"error": {"message": "余额不足", "type": "insufficient_quota", "code": "insufficient_quota"}},
            )
        if "DENYPROXY" in text:
            from litellm.proxy._types import ProxyException

            raise ProxyException(message="余额不足", type="insufficient_quota", param=None, code=402)
        if "DENYVALUE" in text:
            raise ValueError("generic exception from pre_call")
        if os.environ.get("PROBE_RESERVE"):
            import uuid

            t1 = time.perf_counter()
            ok = await _reserve()(keys=["acct:bench", f"hold:{data.get('litellm_call_id') or uuid.uuid4().hex}"], args=[1000, 600])
            _log("reserve_cost", us=(time.perf_counter() - t1) * 1e6, ok=ok)
        _log("pre_call_cost", us=(time.perf_counter() - t0) * 1e6)
        return data

    async def async_post_call_streaming_iterator_hook(self, user_api_key_dict: Any, response: Any, request_data: dict):
        call_id = request_data.get("litellm_call_id")
        n = 0
        seen = ""  # 累积已输出内容：真实上游会把一个词拆到多个块里，逐块匹配会漏（补测发现）
        async for chunk in response:
            n += 1
            try:
                content = chunk.choices[0].delta.content or ""
            except Exception:  # noqa: BLE001
                content = ""
            seen += content
            if "BANNED" in seen:
                _log("truncate", call_id=call_id, at_chunk=n)
                chunk.choices[0].delta.content = ""
                chunk.choices[0].finish_reason = "content_filter"
                yield chunk
                msgs = json.dumps(request_data.get("messages", []), ensure_ascii=False)
                if "BGDRAIN" in msgs:
                    import asyncio

                    async def _drain() -> None:
                        drained = 0
                        async for _ in response:
                            drained += 1
                        _log("bg_drained", call_id=call_id, chunks=drained)

                    _BG.add(t := asyncio.create_task(_drain()))
                    t.add_done_callback(_BG.discard)
                    return
                if "DRAIN" in msgs:
                    drained = 0
                    async for _ in response:  # 读完上游但不下发
                        drained += 1
                    _log("drained", call_id=call_id, chunks=drained)
                return
            yield chunk
        _log("stream_iter_done", call_id=call_id, chunks=n)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        slo = kwargs.get("standard_logging_object") or {}
        _log(
            "success",
            call_id=kwargs.get("litellm_call_id"),
            stream=kwargs.get("stream"),
            usage=getattr(response_obj, "usage", None),
            slo_tokens={k: slo.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
            slo_usage_object=(slo.get("metadata") or {}).get("usage_object"),
            response_cost=kwargs.get("response_cost"),
            key_metadata=(slo.get("metadata") or {}).get("user_api_key_metadata"),
            team_id=(slo.get("metadata") or {}).get("user_api_key_team_id"),
            slo_metadata_keys=sorted((slo.get("metadata") or {}).keys()),
            slo_top_keys=sorted(slo.keys()),
            lp_metadata=(kwargs.get("litellm_params") or {}).get("metadata"),
        )

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        _log("failure", call_id=kwargs.get("litellm_call_id"), exception=str(kwargs.get("exception"))[:300])


probe = ProbeHooks()
