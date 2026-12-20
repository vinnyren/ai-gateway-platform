"""Private state survives a rebuild of the disposable OIDC / database fixtures."""

import json
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from time import time_ns
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from portal_api.probes.receipts import PLANS
from tools.model_probe.bridge import ENDPOINTS

Record = dict[str, Any]
DAY = 86400 * 10**9


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=1)
    target: str = Field(min_length=2, max_length=48)


class Channel(Command):
    enabled: bool
    rpm: int = Field(ge=1, le=6)
    timeout: int = Field(ge=10, le=120)


class Listing(Command):
    title: str = Field(min_length=1, max_length=50)
    listed: bool
    limit: int = Field(ge=64, le=4096)
    inputRate: int = Field(ge=0, le=1000 * 10**6)
    outputRate: int = Field(ge=0, le=1000 * 10**6)


class Route(Command):
    alias: str
    enabled: bool


class Run(Command):
    action: Literal["test", "play"]
    prompt: str = Field(min_length=1, max_length=4000)
    id: str = Field(pattern=r"^[0-9a-f]{32}$")


def initial() -> Record:
    return {
        "revision": 1,
        "channels": {
            p: dict(enabled=True, rpm=5, timeout=60, endpoint=url.removesuffix("/chat/completions"))
            for p, url in ENDPOINTS.items()
        },
        "models": {
            a: dict(
                provider=p,
                model=m,
                title=m,
                listed=False,
                limit=1024,
                inputRate=10**6,
                outputRate=3 * 10**6,
                checked=None,
            )
            for a, (p, m) in PLANS.items()
        },
        "routes": {"exp/" + a: dict(alias=a, enabled=True) for a in PLANS},
    }


def configure(state: Record, cmd: Channel | Listing | Route) -> None:
    if cmd.revision != state["revision"]:
        raise HTTPException(409, "配置已改变，请刷新后重新核对")
    target = cmd.target
    data = cmd.model_dump(exclude={"target", "revision"})
    if isinstance(cmd, Channel) and target in state["channels"]:
        state["channels"][target].update(data)
    elif isinstance(cmd, Listing) and target in PLANS:
        model = state["models"][target]
        if cmd.listed and (
            not model["checked"] or not state["channels"][model["provider"]]["enabled"]
        ):
            raise HTTPException(409, "请先启用渠道并完成该版本的真实试调")
        model.update(data)
    elif isinstance(cmd, Route) and target in state["routes"] and cmd.alias in PLANS:
        if cmd.enabled and not available(state, cmd.alias):
            raise HTTPException(409, "请选择已上架且渠道启用的模型")
        state["routes"][target].update(data)
    else:
        raise HTTPException(422, "仅允许预置的个人套餐和模型")
    state["revision"] += 1


def available(state: Record, alias: str) -> bool:
    model = state["models"][alias]
    return bool(
        model["listed"] and model["checked"] and state["channels"][PLANS[alias][0]]["enabled"]
    )


def resolve(state: Record, cmd: Run) -> Record:
    if cmd.revision != state["revision"]:
        raise HTTPException(409, "配置已改变，请刷新后核对实际目标")
    if cmd.action == "test":
        alias = cmd.target
        if alias not in PLANS:
            raise HTTPException(422, "请选择预置模型")
        route = "probe/" + alias
    else:
        route = cmd.target
        item = state["routes"].get(route)
        if not item or not item["enabled"] or not available(state, item["alias"]):
            raise HTTPException(409, "路由已停用、渠道未启用或模型已下架")
        alias = item["alias"]
    provider, model = PLANS[alias]
    channel = state["channels"][provider]
    if not channel["enabled"]:
        raise HTTPException(409, "渠道未启用")
    listing = state["models"][alias]
    return dict(
        id=cmd.id,
        action=cmd.action,
        route=route,
        alias=alias,
        provider=provider,
        model=model,
        revision=state["revision"],
        inputRate=listing["inputRate"],
        outputRate=listing["outputRate"],
        timeout=channel["timeout"],
        limit=listing["limit"],
        tokens=None,
        prompt=None,
        completion=None,
        amount=None,
        verified=False,
        first=None,
        reference="",
        http=0,
        finish="",
        error="",
        steps=[],
        link="",
    )


def private(path: Path) -> str:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not stat.S_ISREG(info.st_mode):
        raise PermissionError("需本机用户独占文件")
    return path.read_text().strip()


class Store:
    def __init__(self, root: Path):
        info = root.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or not stat.S_ISDIR(info.st_mode):
            raise PermissionError("仅允许本机用户目录")
        self.root = root
        self.db = root / "internal.sqlite3"
        self.db.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY, started INTEGER, provider TEXT, value TEXT);
            """)
            db.execute("INSERT OR IGNORE INTO config VALUES (1,?)", (json.dumps(initial()),))
            db.execute("DELETE FROM calls WHERE started<?", (time_ns() - 14 * DAY,))
            for (raw,) in db.execute(
                "SELECT value FROM calls WHERE json_extract(value,'$.end') IS NULL"
            ).fetchall():
                row = json.loads(raw)
                row.update(end=time_ns(), error="interrupted")
                db.execute("UPDATE calls SET value=? WHERE id=?", (json.dumps(row), row["id"]))

    def state(self) -> Record:
        with closing(sqlite3.connect(self.db)) as db:
            result: Record = json.loads(
                db.execute("SELECT value FROM config WHERE id=1").fetchone()[0]
            )
            return result

    def save(self, state: Record, row: Record | None = None) -> None:
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE config SET value=? WHERE id=1", (json.dumps(state),))
            if row:
                db.execute("UPDATE calls SET value=? WHERE id=?", (json.dumps(row), row["id"]))

    def history(self) -> list[Record]:
        with closing(sqlite3.connect(self.db)) as db:
            return [
                json.loads(raw)
                for (raw,) in db.execute(
                    "SELECT value FROM calls WHERE started>? ORDER BY started DESC",
                    (time_ns() - 14 * DAY,),
                )
            ]

    def begin(self, row: Record, rpm: int) -> None:
        with closing(sqlite3.connect(self.db)) as db, db:
            if db.execute("SELECT 1 FROM calls WHERE id=?", (row["id"],)).fetchone():
                raise HTTPException(409, "本次请求已受理，请刷新查看记录")
            n = db.execute(
                "SELECT count(*) FROM calls WHERE provider=? AND started>?",
                (row["provider"], time_ns() - 60 * 10**9),
            ).fetchone()[0]
            if n >= rpm:
                raise HTTPException(429, "已达到个人渠道的每分钟上限，请稍后再试")
            db.execute(
                "INSERT INTO calls VALUES (?,?,?,?)",
                (row["id"], row["start"], row["provider"], json.dumps(row)),
            )
