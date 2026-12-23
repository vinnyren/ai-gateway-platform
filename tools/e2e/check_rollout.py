"""Read-only check of the isolated two-node price trial. No changes to business data."""

import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg


async def main(log: Path) -> None:
    target = os.environ["TEST_PRICE_LEDGER"]
    parsed = urlsplit(target)
    if parsed.hostname != "127.0.0.1" or not parsed.path.startswith("/portal_e2e_"):
        raise ValueError("仅可读取回环地址上的隔离验收库")
    calls = {}
    for line in (await asyncio.to_thread(log.read_text)).splitlines():
        if line.startswith("PRICE_CALL "):
            _, stage, cohort, node, call, elapsed_text = line.split()
            calls[stage, cohort, node] = (call, int(elapsed_text))
    assert len(calls) == len({x[0] for x in calls.values()}) == 12
    conn = await asyncpg.connect(target)
    try:
        async with conn.transaction(readonly=True):
            rows = await conn.fetch(
                """
                SELECT call_id,customer_org_id,usage,price_version,bill_micros,ledger_txn_id
                FROM usage_record WHERE call_id=ANY($1) AND succeeded AND NOT unpriced
            """,
                [value[0] for value in calls.values()],
            )
            assert len(rows) == 12
            by_id = {r["call_id"]: r for r in rows}
            base = by_id[calls["base", "pilot", "0"][0]]["price_version"]
            release = await conn.fetchrow(
                "SELECT orgs,base FROM price_release WHERE version=$1", base + 1
            )
            assert release and release["base"] == base
            assert len(release["orgs"]) * 10 == await conn.fetchval(
                "SELECT count(*) FROM customer_org"
            )
            orgs: dict[str, object] = {}
            for (phase, group, node), (call_id, elapsed) in calls.items():
                record = by_id[call_id]
                org = record["customer_org_id"]
                assert orgs.setdefault(group, org) == org
                assert (org in release["orgs"]) == (group == "pilot")
                double = phase == "canary" and group == "pilot"
                version = base + (2 if phase == "rollback" else int(double))
                assert record["price_version"] == version
                # 本机 metro-chat 的基础单价为每百万输入 2 元、输出 8 元，缓存按输入价。
                usage = json.loads(record["usage"])
                prompt = sum(
                    usage.get(k, 0)
                    for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens")
                )
                expected = (2 * prompt + 8 * usage["output_tokens"]) * (2 if double else 1)
                assert record["ledger_txn_id"] and record["bill_micros"] == expected > 0
                if phase == "rollback":
                    assert elapsed <= 5000
                print(
                    phase, group, node, version, prompt, usage["output_tokens"], expected, elapsed
                )
            assert len(set(orgs.values())) == 2
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
