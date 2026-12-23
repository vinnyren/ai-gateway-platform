"""浏览器测试手动推进一次投递。只在 E2E_DELIVERY=1 的隔离测试台挂载。"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID, uuid4

import pytest
from delivery_inbox import HOST, inbox
from fastapi import FastAPI
from sqlalchemy import text

from gateway_ext import downstream
from gw_contracts import digest, valkey
from portal_api import billing_delivery, duty_mail, notifications
from portal_api.api import digest_routes

DIRECTORY = {"当班甲": "primary@inbox.invalid", "备班乙": "backup@inbox.invalid"}


def mount_delivery_fixture(app: FastAPI) -> None:
    config = app.state.settings
    config.duty_mailboxes = DIRECTORY
    lock = asyncio.Lock()

    @app.post("/e2e/delivery/{kind}")
    async def dispatch(
        kind: Literal["duty", "retry", "risk", "billing"], org: UUID | None = None
    ) -> dict[str, int]:
        factory = app.state.sessionmaker
        now = datetime.now(UTC)
        if kind == "billing":
            async with factory.begin() as db:
                await db.execute(
                    text(
                        "UPDATE billing_digest SET changed_at=now()-interval '40 days' "
                        "WHERE org=:org"
                    ),
                    {"org": org},
                )
            await digest_routes.deliver(factory, now)
        async with lock:
            with TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
                async with inbox(Path(tmp), patch) as receiver:
                    settings = config.model_copy(
                        update={
                            "smtp_host": HOST,
                            "smtp_port": receiver.smtp_port,
                            "smtp_security": "none",
                            "smtp_from": "portal@inbox.invalid",
                            "smtp_username": "",
                        }
                    )
                    mailer = notifications.SmtpMailer.create(settings)
                    if kind in {"duty", "retry"}:
                        if kind == "duty":
                            receiver.refusals = {DIRECTORY["备班乙"]: 550}
                        await duty_mail.deliver(factory, mailer, settings)
                        return {"mail": len(receiver.mail)}
                    await notifications.deliver(factory, mailer, settings)
                    prefix = f"e2e:{uuid4()}:"
                    for name in ("PENDING", "RISK_PENDING", "RECEIPT"):
                        patch.setattr(digest, name, prefix + getattr(digest, name))
                    async with valkey.connect(settings.valkey_url) as cache:
                        patch.setattr(downstream, "_shared_client", lambda: cache)
                        await billing_delivery.publish(factory, settings.valkey_url, now)
                        while await downstream.dispatch_digest(risk=kind == "risk"):
                            pass
                        await billing_delivery.publish(factory, settings.valkey_url, now)
                    return {"mail": len(receiver.mail), "signed": len(receiver.callbacks)}
