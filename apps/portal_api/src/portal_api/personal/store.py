"""PG request idempotency and transport evidence, no mutable model configuration."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.internal_models import InternalModels

Record = dict[str, Any]


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=1)
    target: str = Field(min_length=1, max_length=57)


class Run(Command):
    action: Literal["test", "play"]
    prompt: str = Field(min_length=1, max_length=4000)
    id: str = Field(pattern=r"^[0-9a-f]{32}$")


async def history(session: AsyncSession) -> list[Record]:
    rows = await session.scalars(
        text("""
      SELECT evidence FROM internal_call_receipt
      WHERE started_at>now()-interval '14 days'
      ORDER BY started_at DESC
    """),
    )
    return [
        dict(r, callRef=hashlib.sha256(("live-" + r["id"]).encode()).hexdigest()[:16]) for r in rows
    ]


async def insert(session: AsyncSession, token: str, row: Record, *, rpm: int | None = None) -> None:
    if rpm is not None:
        n = await session.scalar(
            text("""
            SELECT count(*) FROM internal_call_receipt
            WHERE evidence->>'connectionId'=:connection
              AND started_at>now()-interval '60 seconds'
        """),
            dict(connection=row["connectionId"]),
        )
        if n >= rpm:
            raise HTTPException(429, "已达到个人渠道的每分钟上限")
    found = await session.scalar(
        text("""
      INSERT INTO internal_call_receipt
        (request_id,token_id,channel_id,price_version,started_at,evidence)
      VALUES(:id,:token,:channel,:version,:started,CAST(:evidence AS jsonb))
      ON CONFLICT DO NOTHING RETURNING request_id
    """),
        dict(
            id=row["id"],
            token=uuid.UUID(token),
            channel=uuid.UUID(row["channelId"]),
            version=row["priceVersion"],
            started=datetime.fromtimestamp(row["start"] / 1e9, UTC),
            evidence=json.dumps(row),
        ),
    )
    if not found:
        raise HTTPException(409, "本次请求已受理，请刷新查看记录")


async def save(session: AsyncSession, row: Record) -> None:
    await session.execute(
        text("UPDATE internal_call_receipt SET evidence=CAST(:e AS jsonb) WHERE request_id=:id"),
        {"e": json.dumps(row), "id": row["id"]},
    )


async def resolve(scope: InternalModels, session: AsyncSession, cmd: Run) -> Record:
    state = await scope.config(session)
    if cmd.revision != state["revision"]:
        raise HTTPException(409, "配置已改变，请刷新后核对实际目标")
    if cmd.action == "test":
        alias = cmd.target
        route = "probe/" + alias
    else:
        route = cmd.target
        alias = await scope.target(session, route)
    if alias not in state["models"]:
        raise HTTPException(422, "请选择已登记的内部模型")
    model = state["models"][alias]
    channel = state["channels"][alias]
    if (
        not channel["ready"]
        or not model["priced"]
        or (cmd.action == "play" and not model["available"])
    ):
        raise HTTPException(409, "路由、发布、渠道或价目尚未就绪")
    return dict(
        id=cmd.id,
        action=cmd.action,
        route=route,
        alias=alias,
        provider=model["provider"],
        model=model["model"],
        channelId=channel["id"],
        credentialVersion=channel["credentialVersion"],
        connectionId=channel["connectionId"],
        channel=channel["name"],
        priceVersion=state["priceVersion"],
        revision=state["revision"],
        routeVersion=state["routeVersion"],
        release=model["release"],
        inputRate=model["inputRate"],
        outputRate=model["outputRate"],
        timeout=channel["timeout"],
        limit=model["limit"],
        rpm=channel["rpm"],
        endpoint=channel["endpoint"],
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
