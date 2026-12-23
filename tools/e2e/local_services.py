"""Supervise private, local-only services. Never inherit personal or payment credentials."""

import asyncio
import contextlib
import hashlib
import os
import sqlite3
import sys
import tempfile
from collections.abc import AsyncIterator, Iterable
from pathlib import Path

import asyncpg
import httpx

from gw_contracts.content_archive import ObjectStore


class DiskVouchers(ObjectStore):
    """Local durable transfer receipts. Object names do not become filesystem paths."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink() or folder.stat().st_mode & 0o077:
            raise PermissionError("unsafe receipt directory")

    def file(self, key: str) -> Path:
        return self.folder / hashlib.sha256(key.encode()).hexdigest()

    async def put(self, key: str, body: bytes) -> None:
        with tempfile.NamedTemporaryFile(dir=self.folder, delete=False) as tmp:
            tmp.write(body)
        os.replace(tmp.name, self.file(key))

    async def get(self, key: str) -> bytes | None:
        try:
            return self.file(key).read_bytes()
        except FileNotFoundError:
            return None

    async def delete(self, keys: Iterable[str]) -> int:
        count = 0
        for key in keys:
            try:
                self.file(key).unlink()
                count += 1
            except FileNotFoundError:
                pass
        return count


async def migrate(path: Path, url: str) -> None:
    """Import prior test receipts once. Never repair differences on restart."""
    marker = path.with_suffix(".initialized")
    if marker.exists():
        if not await asyncio.to_thread(path.is_file):
            raise RuntimeError("本机收付账簿丢失，请恢复备份")
        return
    from local_clearing import clearing

    staging = path.with_suffix(".new")
    staging.unlink(missing_ok=True)
    clearing(staging, b"unused", 0)
    sql = await asyncpg.connect(url.replace("postgresql+asyncpg:", "postgresql:"))
    try:
        rows = await sql.fetch("SELECT * FROM sandbox_receipt")
        orders = await sql.fetch(
            "SELECT out_trade_no,amount_micros FROM payment_order WHERE channel='sandbox'"
        )
    finally:
        await sql.close()
    with contextlib.closing(sqlite3.connect(staging)) as db, db:
        db.execute("CREATE TABLE migration (count INTEGER)")
        db.execute("INSERT INTO migration VALUES(?)", (len(rows),))
        db.executemany(
            "INSERT INTO journal VALUES(?, '#', ?, '', 0)",
            [(o["out_trade_no"], o["amount_micros"]) for o in orders],
        )
        db.executemany(
            "INSERT INTO journal VALUES(?,?,?,?,?)",
            [
                (
                    r["trade"],
                    r["refund"],
                    r["amount_micros"],
                    r["captured_at"].isoformat(),
                    r["delayed"],
                )
                for r in rows
            ],
        )
    staging.chmod(0o600)
    staging.replace(path)
    marker.touch(mode=0o600)


@contextlib.asynccontextmanager
async def supervise(
    root: Path | None, url: str, port: int, secret: str
) -> AsyncIterator[Path | None]:
    if not root and os.getenv("E2E_LOCAL_SERVICES") != "1":
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="gw-", dir="/tmp") as folder:
        sockets = Path(folder)
        state = root or sockets
        await migrate(state / "clearing.db", url)
        # Only the disposable process reads the one-use login secret for the test merchant.
        key = sockets / "signing"
        key.write_text(secret)
        key.chmod(0o600)
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            __file__,
            str(sockets),
            str(state),
            str(port),
            env={
                name: os.environ[name]
                for name in (
                    "PATH",
                    "LANG",
                    "HOME",
                    "E2E_WEIGHT_PORT",
                    "E2E_WEIGHT_ALIAS",
                    "E2E_MODEL_KEY_FILE",
                )
                if name in os.environ
            },
            stdin=asyncio.subprocess.PIPE,
        )
        try:
            async with httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=str(sockets / "clearing")),
                base_url="http://local",
                timeout=1,
                trust_env=False,
            ) as client:
                for _ in range(180):
                    if child.returncode is not None:
                        raise RuntimeError("本机独立服务启动失败")
                    try:
                        if (await client.get("/health")).status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise RuntimeError("本机收付服务未响应")
            yield sockets
        finally:
            if child.stdin:
                child.stdin.close()
            try:
                await asyncio.wait_for(child.wait(), 8)
            except TimeoutError:
                child.terminate()
                await child.wait()


async def serve(sockets: Path, state: Path, port: int) -> None:
    import uvicorn
    from local_clearing import clearing
    from local_nodes import Nodes

    os.umask(0o077)
    secret = (sockets / "signing").read_bytes()
    (sockets / "signing").unlink()
    nodes = Nodes(sockets, state)
    await nodes.start()
    server = uvicorn.Server(
        uvicorn.Config(
            clearing(state / "clearing.db", secret, port),
            uds=str(sockets / "clearing"),
            log_level="warning",
            access_log=False,
        )
    )
    task = asyncio.create_task(server.serve())
    loop = asyncio.get_running_loop()
    stop = loop.create_future()
    loop.add_reader(0, lambda: None if stop.done() else stop.set_result(True))
    await asyncio.wait([stop, task], return_when=asyncio.FIRST_COMPLETED)
    loop.remove_reader(0)
    server.should_exit = True
    await task
    await nodes.close()


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])))
