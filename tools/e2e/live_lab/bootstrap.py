"""Rehydrate the disposable demo only. This is never consulted by request dispatch.

The pre-upgrade SQLite fixture is opened read-only once. The new checkpoint is
an export of the platform records for rebuilding disposable test databases.
"""

import json
import os
import sqlite3
import stat
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from time import time_ns
from typing import Any

from sqlalchemy import select

from portal_api import audit, price_book
from portal_api.api.catalog_routes import save_listing
from portal_api.api.schemas import ModelListingIn
from portal_api.models import PriceBookVersion
from portal_api.probes.receipts import PLANS

from .store import history, insert

Record = dict[str, Any]
SNAPSHOT = "platform-fixture.json"


def check_root(root: Path) -> None:
    info = root.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not stat.S_ISDIR(info.st_mode):
        raise PermissionError("仅允许本机用户目录")


def load(root: Path) -> Record:
    if (root / SNAPSHOT).exists():
        return dict(json.loads((root / SNAPSHOT).read_text()))
    old = root / "internal.sqlite3"
    if not old.exists():
        return {"config": {}, "history": []}
    with closing(sqlite3.connect(old.as_uri() + "?mode=ro", uri=True)) as db:
        config = json.loads(db.execute("SELECT value FROM config WHERE id=1").fetchone()[0])
        rows = [json.loads(r[0]) for r in db.execute("SELECT value FROM calls ORDER BY started")]
    return {"config": config, "history": rows}


async def checkpoint(app: Any) -> None:
    from .identity import checkpoint_access

    root = app.state.live_root
    scope = app.state.internal_models
    async with app.state.sessionmaker() as db:
        access = await checkpoint_access(app, db)
        config = await scope.config(db)
        rows = await history(db, app.state.live_identity["token_id"])
        versions = {config["priceVersion"], *(r["priceVersion"] for r in rows)}
        books = {
            str(b.version): {
                name: entry for name, entry in b.content["channels"].items() if name in scope.names
            }
            for b in await db.scalars(
                select(PriceBookVersion).where(PriceBookVersion.version.in_(versions))
            )
        }
    tmp = root / (SNAPSHOT + ".tmp")
    with tmp.open("w") as out:
        tmp.chmod(0o600)
        json.dump(dict(config=config, history=rows, books=books, access=access), out)
    tmp.replace(root / SNAPSHOT)


async def restore(app: Any, client: Any, idp: Any, subject: str) -> None:
    scope = app.state.plan_adapter
    seed = load(app.state.live_root)
    config = seed["config"]
    items = config.get("models", {})
    actor = audit.Actor(subject=subject, realm="staff")
    async with app.state.sessionmaker() as db:
        base = await price_book.latest(db)
        if not base:
            raise RuntimeError("缺少平台演示价目")
        template: Record = deepcopy(base.content)
    entries = {}
    for a in PLANS:
        m = items.get(a, {})
        entries["live-" + a] = dict(
            model="exp/" + a,
            cost=dict(
                currency="CNY",
                input=m.get("inputRate", 1000000),
                output=m.get("outputRate", 3000000),
            ),
        )
    versions = {}
    books = seed.get("books", {"0": entries})
    current = str(config.get("priceVersion", 0))
    # Only the sandbox seed has access to the fake identities. UI edits always
    # use the regular maker/checker process with a second login.
    for v in sorted(books, key=lambda k: (k == current, int(k))):
        content = deepcopy(template)
        content["channels"].update(books[v])
        proposal = await client.post(
            "/api/v1/price-books/publish-requests",
            json={"content": content, "reason": "恢复内部测试渠道成本价，不增加客户售价"},
            headers=idp.headers("staff", "ops"),
        )
        proposal.raise_for_status()
        approval = await client.post(
            "/api/v1/approvals/" + proposal.json()["id"] + "/approve",
            json={},
            headers=idp.headers("staff", "finance"),
        )
        approval.raise_for_status()
        async with app.state.sessionmaker() as db:
            latest = await price_book.latest(db)
            if not latest or latest.approval_id.hex != proposal.json()["id"].replace("-", ""):
                raise RuntimeError("内部成本价未通过发布校验")
            versions[v] = latest.version
    ids = {}
    for alias, (provider, model) in PLANS.items():
        prev = config.get("channels", {})
        c = prev.get(alias, prev.get(provider, {}))
        result = await client.post(
            "/api/v1/channels",
            json=dict(
                name="live-" + alias,
                model="exp/" + alias,
                compliance_level="internal_experiment",
                model_kind="small_chat" if alias == "ernie-light" else "large_chat",
                provider="openai_compatible",
                base_url=scope.endpoints[provider],
                upstream_model=model,
                timeout_seconds=c.get("timeout", 120 if provider == "QF" else 60),
                rpm=c.get("rpm", 5),
                max_retries=0,
            ),
        )
        result.raise_for_status()
        ids[alias] = result.json()["id"]
        if not c.get("enabled", True):
            res = await client.patch("/api/v1/channels/" + ids[alias], json={"status": "disabled"})
            res.raise_for_status()
    app.state.internal_models = scope
    rows = []
    async with app.state.sessionmaker.begin() as session:
        for row in seed["history"]:
            if row["start"] < time_ns() - 14 * 86400 * 10**9:
                continue
            a = row["alias"]
            if row["model"] != PLANS[a][1]:
                raise ValueError("unrecognized historical model")
            if not row.get("routeVersion"):
                row["imported"] = True
            row.update(
                channelId=ids[a],
                channel="live-" + a,
                link="",
                priceVersion=versions[str(row.get("priceVersion", 0))],
            )
            if not row.get("end"):
                row.update(error="interrupted", end=time_ns())
            await insert(session, app.state.live_identity["token_id"], row)
            rows.append(row)
        for alias, (provider, model) in PLANS.items():
            m = items.get(alias, {})
            listing = ModelListingIn(
                display_name=m.get("title", model),
                vendor=provider,
                hidden=not m.get("listed", False),
                capabilities=["chat"],
            )
            await save_listing(session, actor, "exp/" + alias, listing)
            await scope.write_release(
                session, actor, "exp/" + alias, listing, m.get("limit", 1024), versions[current]
            )
        await scope.publish(
            session,
            actor,
            config.get("routes", {"exp/" + a: dict(alias=a, enabled=True) for a in PLANS}),
        )
    for row in rows:
        await app.state.sync_receipt(row)
    await checkpoint(app)
    app.state.checkpoint_internal = lambda: checkpoint(app)
