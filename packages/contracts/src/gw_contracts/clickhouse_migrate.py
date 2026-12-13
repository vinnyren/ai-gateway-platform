"""ClickHouse 用量库 schema 迁移（portal_worker 执行，portal_api 测试也用）。

按文件名顺序执行 clickhouse_migrations/*.sql，每个文件一条语句。

已执行的版本记在目标库的 schema_migrations 表中。ClickHouse 的 DDL 不是事务性的，
所以每个迁移都必须可重复执行（CREATE ... IF NOT EXISTS、ADD COLUMN IF NOT EXISTS）。

多副本（方案 11.2）：给出集群名时，用量库建为 Replicated 库（``ON CLUSTER`` 在每个副本上创建，
之后的 DDL 经 Keeper 自动同步到全部副本，新增副本也会补齐），表引擎自动改写为对应的
``Replicated*MergeTree``（Keeper 路径取服务端默认值）。迁移文件里只写非复制引擎，
单机与多副本共用一套迁移。会话开启 ``database_replicated_allow_only_replicated_engine``：
万一漏改写，建表直接失败，而不是悄悄建出不复制的表。
"""

import re
from importlib import resources

from gw_contracts.clickhouse import ClickHouse

MIGRATIONS_PACKAGE = "gw_contracts.clickhouse_migrations"

_ENGINE = re.compile(r"(\bENGINE\s*=\s*)(?!Replicated)(\w*MergeTree)\b")
_NAME = re.compile(r"[A-Za-z0-9_-]+")
_REPLICATED_ONLY = {"database_replicated_allow_only_replicated_engine": 1}


class ClickHouseTopologyError(Exception):
    """配置的部署方式（单机/多副本）与库的实际引擎不一致。"""


def migrations() -> list[tuple[str, str]]:
    files = resources.files(MIGRATIONS_PACKAGE)
    return sorted(
        (f.name.removesuffix(".sql"), f.read_text(encoding="utf-8"))
        for f in files.iterdir()
        if f.name.endswith(".sql")
    )


def replicated_ddl(sql: str) -> str:
    """把语句中的 *MergeTree 引擎改写为 Replicated*MergeTree（已是复制引擎的不动）。"""
    return _ENGINE.sub(r"\1Replicated\2", sql)


async def _ensure_database(ch: ClickHouse, cluster: str) -> bool:
    """建库（若不存在）并返回是否为 Replicated 库；与配置不一致时报错。"""
    rows = await ch.query(
        "SELECT engine FROM system.databases WHERE name = {db:String}",
        {"db": ch.database},
        use_db=False,
    )
    if not rows:
        if cluster:
            # ON CLUSTER 不支持查询参数；名称来自部署配置，校验后内联
            if not _NAME.fullmatch(cluster):
                raise ValueError(f"非法的 ClickHouse 集群名：{cluster!r}")
            await ch.command(
                f"CREATE DATABASE IF NOT EXISTS {ch.database} ON CLUSTER '{cluster}' "
                f"ENGINE = Replicated('/clickhouse/databases/{ch.database}', '{{shard}}', "
                "'{replica}')",
                use_db=False,
            )
        else:
            await ch.command(f"CREATE DATABASE IF NOT EXISTS {ch.database}", use_db=False)
        return bool(cluster)
    replicated: bool = rows[0]["engine"] == "Replicated"
    if bool(cluster) != replicated:
        raise ClickHouseTopologyError(
            f"库 {ch.database} 的引擎是 {rows[0]['engine']}，但配置为"
            f"{'多副本（集群 ' + cluster + '）' if cluster else '单机'}。"
            "单机库改多副本须迁移数据，见 deploy/helm/README.md「ClickHouse 多副本」"
        )
    return replicated


async def migrate(ch: ClickHouse, cluster: str = "") -> list[str]:
    """执行未执行过的迁移，返回本次执行的版本。cluster 非空时按多副本建库建表。"""
    replicated = await _ensure_database(ch, cluster)

    def ddl(sql: str) -> str:
        return replicated_ddl(sql) if replicated else sql

    settings = _REPLICATED_ONLY if replicated else None
    await ch.command(
        ddl(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version String, applied_at DateTime64(3, 'UTC') DEFAULT now64(3)) "
            "ENGINE = MergeTree ORDER BY version"
        ),
        settings=settings,
    )
    done = {row["version"] for row in await ch.query("SELECT version FROM schema_migrations")}
    applied = []
    for version, sql in migrations():
        if version in done:
            continue
        await ch.command(ddl(sql), settings=settings)
        await ch.insert("schema_migrations", [{"version": version}])
        applied.append(version)
    return applied
