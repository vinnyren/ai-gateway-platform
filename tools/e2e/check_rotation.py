"""只读核对隔离门户的轮换记录、两个入口的计量和回收状态，不访问令牌明文。"""

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg


async def check(folder: Path) -> str:
    target = os.environ["TEST_ROTATION_LEDGER"]
    parsed = urlsplit(target)
    if parsed.hostname != "127.0.0.1" or not parsed.path.startswith("/portal_e2e_"):
        raise ValueError("仅可读取本机隔离验收库")
    run = json.loads((folder / "request.json").read_text())
    report = json.loads((folder / "samples.json").read_text())
    cutoff = datetime.fromisoformat(report["cutoff"])
    done = report["retired"]
    marks = report["checks"]
    if not marks or len(marks) > report["total"] or not all(m["pass"] for m in marks):
        raise ValueError("检查点异常或缺失")
    if done and len(marks) != report["total"]:
        raise ValueError("回收时检查点不完整")
    success = [s for m in marks for s in m["sample"] if s["status"] == 200]
    receipts = {s["receipt"]: s for s in success}
    if not receipts or len(receipts) != len(success):
        raise ValueError("调用号缺失或重复")
    conn = await asyncpg.connect(target)
    try:
        async with conn.transaction(readonly=True):
            [rotation] = await conn.fetch(
                """
                SELECT a.id,t.id::text AS previous,n.id::text AS replacement,
                       (t.revoked_at IS NOT NULL AND n.revoked_at IS NOT NULL) AS retired
                FROM audit_log a
                JOIN api_token t ON t.id::text=a.resource_id
                JOIN api_token n ON n.id::text=a.after->>'replacement' AND n.previous_id=t.id
                WHERE a.action='token.rotate' AND t.alias=$1 AND n.alias=$2
                  AND t.expires_at=$3 AND (a.after->>'cutoff')::timestamptz=$3
                  AND abs(extract(epoch FROM t.expires_at-a.occurred_at)-$4::float8)<1
                """,
                run["old"],
                run["next"],
                cutoff,
                run["duration"] / 1000,
            )
            rows = await conn.fetch(
                """
                SELECT call_id, token_id, usage, ledger_txn_id, bill_micros
                FROM usage_record WHERE call_id=ANY($1) AND model=$2 AND succeeded AND NOT unpriced
                """,
                list(receipts),
                run["model"],
            )
    finally:
        await conn.close()
    if done and not rotation["retired"]:
        raise ValueError("令牌回收尚未落库")
    if len(rows) != len(receipts) or {r["call_id"] for r in rows} != set(receipts):
        raise ValueError("回执与已定价用量无法逐笔匹配")
    for row in rows:
        call = receipts[row["call_id"]]
        token = rotation["previous" if call["key"] == "旧" else "replacement"]
        usage = json.loads(row["usage"])
        total = sum(
            usage.get(k, 0)
            for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        )
        if row["token_id"] != token or total != call["tokens"]:
            raise ValueError("用量或令牌归属不符")
        if row["bill_micros"] <= 0 or not row["ledger_txn_id"]:
            raise ValueError("缺少本地有价调用的结算凭证")
    if len({r["ledger_txn_id"] for r in rows}) != len(rows):
        raise ValueError("结算凭证重复")
    status = "已完成并回收" if done else "观察中"
    return (
        f"# 轮换账本核对\n\n{status}，轮换审计 #{rotation['id']}，"
        f"已验证 {len(marks)} / {report['total']} 个检查点。\n\n"
        f"{len(rows)} 条成功回执与令牌归属、用量、定价及独立结算凭证逐笔相符。"
        f"隔离账本合计 {sum(r['bill_micros'] for r in rows)} 微元。"
    )


if __name__ == "__main__":
    print(asyncio.run(check(Path(sys.argv[1]))))
