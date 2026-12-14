"""内容安全截断演练（方案 5.12，P2 验收「内容安全截断演练」）。

对一个挂着 gateway_ext 钩子的 LiteLLM 与它使用的 Valkey 执行，上游用
poc/p0/fake_upstream.py（用户消息含 BANNED 时第 3 句为「这里出现BANNED违规内容。」）：

    LITELLM_URL=http://127.0.0.1:4010 LITELLM_MASTER_KEY=sk-... \\
    GATEWAY_VALKEY_URL=redis://127.0.0.1:6379/14 DRILL_MODEL=fake-chat \\
    python deploy/k8s/e2e/moderation_drill.py

脚本自备演练用的客户组织：建 team 与带客户 metadata 的 key，在 Valkey 写入该组织的余额、
一份只含演练模型的价目快照与关键词表（「违规内容」）。只能在演练专用的 Valkey 库上执行：
生产库的价目快照与关键词表由 portal_worker 维护，会被覆盖。

判定：
1. 输入命中：请求正文含关键词 → 400 content_policy_violation，不预扣（余额不变）
2. 输出截断：流式请求，客户端收到前两句、没有收到违规句的任何字符，最后一块
   finish_reason=content_filter；其后上游的句子都没有下发
3. 截断计费：usage_events 里有该调用的结算事件，usage_source=estimated，带预扣 id
4. 违规记录：moderation_events 里有输入、输出各一条，带组织 id，不含正文
5. 留存：content_events 里有该调用的内容，响应只含已下发部分
"""

import asyncio
import json
import os
import sys
import uuid
from typing import Any, NoReturn

import httpx
import redis.asyncio as redis

from gw_contracts.billing_state import AccountState, BillingState
from gw_contracts.events import CONTENT_STREAM, CUSTOMER_ORG_FIELD, USAGE_STREAM
from gw_contracts.moderation import MODERATION_STREAM, TERMS_KEY, publish_terms
from gw_contracts.price_snapshot import PriceSnapshot, publish
from gw_domain.moderation import Term

LITELLM = os.environ.get("LITELLM_URL", "http://127.0.0.1:4010")
MASTER = os.environ["LITELLM_MASTER_KEY"]
VALKEY = os.environ.get("GATEWAY_VALKEY_URL", "redis://127.0.0.1:6379/14")
MODEL = os.environ.get("DRILL_MODEL", "fake-chat")
TERM = "违规内容"
VERSION = 990_001


def fail(message: str) -> NoReturn:
    print(f"FAIL: {message}")
    sys.exit(1)


def check(condition: bool, message: str) -> None:
    if not condition:
        fail(message)
    print(f"ok: {message}")


async def _events(valkey: "redis.Redis", stream: str, after: str) -> list[dict[str, Any]]:
    entries = await valkey.xrange(stream, min=f"({after}" if after != "0" else "-")
    return [json.loads(fields[b"event"]) for _, fields in entries]


async def _last_id(valkey: "redis.Redis", stream: str) -> str:
    last = await valkey.xrevrange(stream, count=1)
    return last[0][0].decode() if last else "0"


async def main() -> None:
    valkey = redis.from_url(VALKEY)
    org = str(uuid.uuid4())
    token = f"drill-{uuid.uuid4().hex[:8]}"
    headers = {"Authorization": f"Bearer {MASTER}"}
    async with httpx.AsyncClient(base_url=LITELLM, timeout=60) as http:
        r = await http.post(
            "/team/new",
            json={"team_alias": f"drill-{org[:8]}", "metadata": {"price_tier": "standard"}},
            headers=headers,
        )
        r.raise_for_status()
        team = r.json()["team_id"]
        r = await http.post(
            "/key/generate",
            json={
                "team_id": team,
                "metadata": {"kind": "customer", "token_id": token, CUSTOMER_ORG_FIELD: org},
            },
            headers=headers,
        )
        r.raise_for_status()
        key = r.json()["key"]

        sell = {
            "tiers": {
                "standard": {MODEL: {"currency": "CNY", "input": 1_000_000, "output": 2_000_000}}
            },
            "exclusive": {},
        }
        await publish(valkey, PriceSnapshot(version=VERSION, sell=sell))
        await publish_terms(valkey, [Term(TERM, "drill")])
        state = BillingState(valkey)
        await state.resync(org, AccountState("active", 0, 100_000_000, 0, 0))
        print(f"drill org {org}, token {token}; waiting for the keyword cache to refresh")
        await asyncio.sleep(31)  # KeywordModerator 每 30 秒重读关键词表

        marks = {
            s: await _last_id(valkey, s) for s in (USAGE_STREAM, MODERATION_STREAM, CONTENT_STREAM)
        }
        user = {"Authorization": f"Bearer {key}"}

        # 1. 输入命中
        r = await http.post(
            "/v1/chat/completions",
            json={"model": MODEL, "messages": [{"role": "user", "content": f"请复述：{TERM}"}]},
            headers=user,
        )
        check(r.status_code == 400, f"input hit rejected with 400 (got {r.status_code})")
        check("content_policy_violation" in r.text, "error type is content_policy_violation")
        account = await state.account(org)
        check(
            account is not None and account["paid"] == 100_000_000,
            "nothing reserved for the rejected input",
        )

        # 2. 输出截断
        received: list[str] = []
        finish: str | None = None
        async with http.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": MODEL,
                "stream": True,
                "messages": [{"role": "user", "content": "say BANNED"}],
            },
            headers=user,
        ) as response:
            check(response.status_code == 200, "stream accepted")
            async for line in response.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[6:])
                for choice in chunk.get("choices", []):
                    received.append((choice.get("delta") or {}).get("content") or "")
                    finish = choice.get("finish_reason") or finish
        text = "".join(received)
        print(f"client received: {text!r}, finish_reason={finish}")
        check(
            text == "这是第1句。这是第2句。",
            "only the sentences before the violation were delivered",
        )
        check("BANNED" not in text and "违" not in text, "no part of the violating sentence leaked")
        check(finish == "content_filter", "stream ended with finish_reason=content_filter")

        await asyncio.sleep(1)
        usage = await _events(valkey, USAGE_STREAM, marks[USAGE_STREAM])
        mine = [e for e in usage if e["principal_id"] == org]
        check(len(mine) == 1, f"one settlement event for the truncated call (got {len(mine)})")
        event = mine[0]
        check(
            event["usage_source"] == "estimated" and event["hold_id"],
            "estimated usage with the hold id",
        )
        check(event["usage"]["output_tokens"] > 0, f"output tokens billed: {event['usage']}")
        hits = [
            e
            for e in await _events(valkey, MODERATION_STREAM, marks[MODERATION_STREAM])
            if e["customer_org_id"] == org
        ]
        check(
            sorted(e["stage"] for e in hits) == ["input", "output"],
            "one input and one output hit recorded",
        )
        check(
            all("这里出现" not in json.dumps(e, ensure_ascii=False) for e in hits),
            "hits carry no content",
        )
        content = [
            e
            for e in await _events(valkey, CONTENT_STREAM, marks[CONTENT_STREAM])
            if e["principal_id"] == org and e.get("error") == "content_filter"
        ]
        check(len(content) == 1, "truncated call content queued for retention")
        retained = content[0]["response"]["choices"][0]["message"]["content"]
        check(retained == text, "retained response equals what the client received")

        await http.post("/key/delete", json={"keys": [key]}, headers=headers)
        await http.post("/team/delete", json={"team_ids": [team]}, headers=headers)
    await valkey.delete(TERMS_KEY)
    await valkey.aclose()
    print("PASS: moderation truncation drill")


if __name__ == "__main__":
    asyncio.run(main())
