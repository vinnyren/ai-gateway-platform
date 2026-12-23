"""Compare an isolated empty-start installation with its temporary pg_restore copy.

For acceptance only. No data creation, backup, restore, or mutation is performed.
Both databases must belong to the loopback test cluster. Print counts only.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import asyncpg


async def snapshot(database: str) -> dict[str, Any]:
    endpoint = os.environ["PORTAL_TEST_ADMIN_URL"]
    if urlsplit(endpoint).hostname != "127.0.0.1" or not re.fullmatch(
        r"portal_e2e_[a-f0-9]{12}(_restore)?", database
    ):
        raise ValueError("只能核对本地隔离数据库")
    result: dict[str, Any] = {}
    db = await asyncpg.connect(endpoint, database=database)
    try:
        async with db.transaction(isolation="repeatable_read", readonly=True):
            result["engine"] = "PostgreSQL " + str(db.get_server_version().major)

            async def append(data: bytes) -> None:
                digest.update(data)

            for table in ("ledger_txn", "ledger_entry", "usage_record", "ledger_account"):
                digest = hashlib.sha256()
                status = await db.copy_from_query(
                    f"SELECT * FROM {table} ORDER BY id", output=append
                )
                result[table] = [int(status.split()[-1]), digest.hexdigest()]
            delta = await db.fetchval("""
           SELECT COALESCE(sum(abs(a.balance_micros-COALESCE(t.amount,0))),0)
           FROM ledger_account a LEFT JOIN
             (SELECT account_id,sum(amount_micros) amount FROM ledger_entry GROUP BY account_id) t
             ON a.id=t.account_id
        """)
            result["difference"] = int(delta)
            imbalanced = await db.fetchval("""
            SELECT count(*) FROM ledger_txn t LEFT JOIN
            (SELECT txn_id,sum(amount_micros) amount,count(*) n FROM ledger_entry GROUP BY txn_id) e
            ON t.id=e.txn_id WHERE e.n IS NULL OR e.n<2 OR e.amount<>0
        """)
            result["balanced"] = imbalanced == 0
    finally:
        await db.close()
    return result


async def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("source")
    args.add_argument("seconds", type=int)
    params = args.parse_args()
    before = await snapshot(params.source)
    after = await snapshot(params.source + "_restore")
    print(
        json.dumps(
            dict(
                at=datetime.now(UTC).isoformat(),
                engine=after["engine"],
                target="logical_snapshot",
                seconds=params.seconds,
                backup_verified=before == after,
                before=before["ledger_txn"][0],
                after=after["ledger_txn"][0],
                entries=after["ledger_entry"][0],
                usage_rows=after["usage_record"][0],
                difference=after["difference"],
                matched_rows=before == after,
                accounts_consistent=after["balanced"] and not after["difference"],
            )
        )
    )
    if before != after or after["difference"] or not after["balanced"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
