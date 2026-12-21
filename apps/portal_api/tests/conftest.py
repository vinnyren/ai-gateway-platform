"""测试数据库夹具。

会话开始时建一个已迁移的模板库，每个测试从模板克隆一个独立数据库（审计表 append-only，
无法在测试间清表）。连接参数取自 PORTAL_TEST_ADMIN_URL；连不上时跳过数据库测试，
除非设置了 PORTAL_REQUIRE_DB=1（CI 设置），此时直接失败。
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.clickhouse_migrate import migrate
from gw_contracts.content_archive import ContentKeyStore, KeyRing, ObjectStore
from portal_api.audit_anchor import AnchorStore
from portal_api.content import ContentArchive
from portal_api.db import make_engine, make_sessionmaker
from portal_api.main import create_app

ADMIN_URL = os.environ.get("PORTAL_TEST_ADMIN_URL", "postgresql://postgres@localhost:5432/postgres")
APP_DIR = Path(__file__).resolve().parents[1]
# 内容留存测试用的 S3 兼容对象存储（本地 SeaweedFS）；不可用时同样受 PORTAL_REQUIRE_DB 约束
S3_URL = os.environ.get("TEST_S3_URL", "http://localhost:8333")
S3_ACCESS_KEY = os.environ.get("TEST_S3_ACCESS_KEY", "gw-access")
S3_SECRET_KEY = os.environ.get("TEST_S3_SECRET_KEY", "gw-secret")
# 成本报表测试用的 ClickHouse（与 portal_worker 测试共用实例，各测试独立库）
CLICKHOUSE_URL = os.environ.get("WORKER_TEST_CLICKHOUSE_URL", "http://localhost:8123")


def _db_url(name: str, driver: str = "postgresql+asyncpg") -> str:
    base = ADMIN_URL.rsplit("/", 1)[0].replace("postgresql://", f"{driver}://", 1)
    return f"{base}/{name}"


async def _admin(sql: str) -> None:
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def template_db() -> Iterator[str]:
    name = f"portal_tpl_{uuid.uuid4().hex[:8]}"
    try:
        asyncio.run(_admin(f'CREATE DATABASE "{name}"'))
    except (OSError, asyncpg.PostgresError) as exc:
        if os.environ.get("PORTAL_REQUIRE_DB") == "1":
            raise
        pytest.skip(f"PostgreSQL 不可用：{exc}")
    cfg = Config(str(APP_DIR / "alembic.ini"))
    cfg.attributes["database_url"] = _db_url(name)
    command.upgrade(cfg, "head")
    yield name
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def database_url(template_db: str) -> AsyncIterator[str]:
    name = f"portal_t_{uuid.uuid4().hex[:8]}"
    await _admin(f'CREATE DATABASE "{name}" TEMPLATE "{template_db}"')
    yield _db_url(name)
    await _admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
async def sessionmaker(database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = make_engine(database_url)
    yield make_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
def litellm() -> FakeLiteLLM:
    return FakeLiteLLM()


@pytest.fixture
async def objects() -> AsyncIterator[ObjectStore]:
    """共用一个测试桶，每个测试一个独立根前缀。

    SeaweedFS 每个桶独占一组卷，逐测试建桶会很快耗尽卷配额。
    """
    store = ObjectStore.create(
        S3_URL, "gw-test", S3_ACCESS_KEY, S3_SECRET_KEY, root=f"portal-{uuid.uuid4().hex[:8]}"
    )
    try:
        await store.ensure_bucket()
    except (BotoCoreError, ClientError) as exc:
        if os.environ.get("PORTAL_REQUIRE_DB") == "1":
            raise
        pytest.skip(f"S3 不可用：{exc}")
    yield store
    await store.delete_prefix("")


@pytest.fixture
async def anchors(objects: ObjectStore) -> AnchorStore:
    """审计锚点：共用一个开启对象锁定的测试桶（短保留期），每个测试一个根前缀。"""
    store = AnchorStore(objects.client, "gw-test-anchor", 1, root=objects.root)
    await store.ensure_bucket()
    return store


@pytest.fixture
async def anchor_client(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    anchors: AnchorStore,
) -> AsyncIterator[httpx.AsyncClient]:
    async with _app_client(sessionmaker, idp, litellm, anchors=anchors) as c:
        yield c


@pytest.fixture
async def archive(database_url: str, objects: ObjectStore) -> AsyncIterator[ContentArchive]:
    engine = make_engine(database_url)
    yield ContentArchive(ContentKeyStore(engine, KeyRing.parse(f"k1:{'A' * 43}=")), objects)
    await engine.dispose()


@pytest.fixture
async def ch() -> AsyncIterator[ClickHouse]:
    # Docker 共享宿主并发迁移时 DDL 可能超过常规查询的 30 秒上限。
    client = ClickHouse.create(CLICKHOUSE_URL, f"portal_t_{uuid.uuid4().hex[:8]}", timeout=90)
    try:
        await client.command("SELECT 1", use_db=False)
    except httpx.HTTPError as exc:
        await client.aclose()
        if os.environ.get("PORTAL_REQUIRE_DB") == "1":
            raise
        pytest.skip(f"ClickHouse 不可用：{exc}")
    try:
        await migrate(client)
        yield client
    finally:
        try:
            await client.command(f"DROP DATABASE IF EXISTS {client.database}", use_db=False)
        finally:
            await client.aclose()


def _app_client(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    content: ContentArchive | None = None,
    clickhouse: ClickHouse | None = None,
    anchors: AnchorStore | None = None,
    payment_gateways: dict[Any, Any] | None = None,
    vouchers: Any = None,
) -> httpx.AsyncClient:
    app = create_app(
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        content=content,
        clickhouse=clickhouse,
        anchors=anchors,
        payment_gateways=payment_gateways,
        vouchers=vouchers,
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal")


@pytest.fixture
async def client(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, litellm: FakeLiteLLM
) -> AsyncIterator[httpx.AsyncClient]:
    async with _app_client(sessionmaker, idp, litellm) as c:
        yield c


@pytest.fixture
def payment_channels() -> dict[Any, Any]:
    """测试可覆盖：注入支付渠道。"""
    return {}


@pytest.fixture
async def payment_client(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    payment_channels: dict[Any, Any],
    payment_vouchers: Any,
) -> AsyncIterator[httpx.AsyncClient]:
    """接入支付渠道与凭证存储的门户。"""
    async with _app_client(
        sessionmaker, idp, litellm, payment_gateways=payment_channels, vouchers=payment_vouchers
    ) as c:
        yield c


@pytest.fixture
def payment_vouchers() -> Any:
    return None


@pytest.fixture
async def content_client(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    archive: ContentArchive,
) -> AsyncIterator[httpx.AsyncClient]:
    """接入对象存储的门户（调阅需要）。"""
    async with _app_client(sessionmaker, idp, litellm, archive) as c:
        yield c


@pytest.fixture
async def report_client(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> AsyncIterator[httpx.AsyncClient]:
    """接入 ClickHouse 的门户（成本报表需要）。"""
    async with _app_client(sessionmaker, idp, litellm, clickhouse=ch) as c:
        yield c
