"""ClickHouse 用量库 schema 迁移（portal_worker 执行，portal_api 测试也用）。

按文件名顺序执行 clickhouse_migrations/*.sql，每个文件一条语句。

已执行的版本记在目标库的 schema_migrations 表中。ClickHouse 的 DDL 不是事务性的，
所以每个迁移都必须可重复执行（CREATE ... IF NOT EXISTS、ADD COLUMN IF NOT EXISTS）。
"""

from importlib import resources

from gw_contracts.clickhouse import ClickHouse

MIGRATIONS_PACKAGE = "gw_contracts.clickhouse_migrations"


def migrations() -> list[tuple[str, str]]:
    files = resources.files(MIGRATIONS_PACKAGE)
    return sorted(
        (f.name.removesuffix(".sql"), f.read_text(encoding="utf-8"))
        for f in files.iterdir()
        if f.name.endswith(".sql")
    )


async def migrate(ch: ClickHouse) -> list[str]:
    """执行未执行过的迁移，返回本次执行的版本。"""
    await ch.command(f"CREATE DATABASE IF NOT EXISTS {ch.database}", use_db=False)
    await ch.command(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version String, applied_at DateTime64(3, 'UTC') DEFAULT now64(3)) "
        "ENGINE = MergeTree ORDER BY version"
    )
    done = {row["version"] for row in await ch.query("SELECT version FROM schema_migrations")}
    applied = []
    for version, sql in migrations():
        if version in done:
            continue
        await ch.command(sql)
        await ch.insert("schema_migrations", [{"version": version}])
        applied.append(version)
    return applied
