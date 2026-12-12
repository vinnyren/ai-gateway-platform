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

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.db import make_engine, make_sessionmaker
from portal_api.main import create_app

ADMIN_URL = os.environ.get("PORTAL_TEST_ADMIN_URL", "postgresql://postgres@localhost:5432/postgres")
APP_DIR = Path(__file__).resolve().parents[1]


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
async def client(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, litellm: FakeLiteLLM
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        sessionmaker=sessionmaker, token_verifier=idp.verifier(), litellm=litellm.admin()
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as c:
        yield c
