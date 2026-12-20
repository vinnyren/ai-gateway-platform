"""Test-only acquiring and invoice service. Private Unix socket, separate SQLite journal.

No merchant SDK, caller-selected URLs, customer data, bank accounts or live money.
"""

import hashlib
import hmac
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    trade: str = Field(min_length=1, max_length=120)
    amount: int = Field(gt=0, le=2**63 - 1)
    refund: str = Field(default="", max_length=80)
    total: int = Field(default=0, ge=0)
    delayed: bool = False


def clearing(path: Path, secret: bytes, port: int) -> FastAPI:
    app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)
    callback = f"http://127.0.0.1:{port}/api/v1/payments/sandbox/notify"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS journal (
            trade TEXT, ref TEXT, amount INTEGER NOT NULL CHECK(amount>0),
            captured TEXT NOT NULL, delayed INTEGER NOT NULL,
            PRIMARY KEY(trade,ref)
        );
        CREATE TABLE IF NOT EXISTS invoices (
            invoice TEXT, red INTEGER, amount INTEGER NOT NULL,
            receipt TEXT UNIQUE NOT NULL, PRIMARY KEY(invoice,red)
        );
        """)

    def entries(db: sqlite3.Connection, trade: str) -> dict[str, int]:
        return dict(db.execute("SELECT ref,amount FROM journal WHERE trade=?", (trade,)))

    @app.post("/entry/{kind}")
    async def record(
        kind: Literal["order", "capture", "refund", "issue", "reverse"], e: Entry
    ) -> dict[str, Any]:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if kind in ("issue", "reverse"):
                red = int(kind == "reverse")
                original = db.execute(
                    "SELECT amount FROM invoices WHERE invoice=? AND red=0", (e.trade,)
                ).fetchone()
                if red and (not original or original[0] != e.amount):
                    raise HTTPException(409, "no matching original invoice")
                db.execute(
                    "INSERT OR IGNORE INTO invoices VALUES(?,?,?,?)",
                    (
                        e.trade,
                        red,
                        e.amount,
                        ("LOCAL-R-" if red else "LOCAL-I-") + uuid.uuid4().hex,
                    ),
                )
                receipt, amount = db.execute(
                    "SELECT receipt,amount FROM invoices WHERE invoice=? AND red=?", (e.trade, red)
                ).fetchone()
                if amount != e.amount:
                    raise HTTPException(409, "invoice amount changed")
                return {"reference": receipt}
            ledger = entries(db, e.trade)
            key = {"order": "#", "capture": "", "refund": e.refund}[kind]
            if key in ledger and ledger[key] != e.amount:
                raise HTTPException(409, "conflicting payment retry")
            if kind == "capture" and "#" not in ledger:
                raise HTTPException(409, "unknown order")
            if kind == "refund" and (
                not key
                or key == "#"
                or ledger.get("") != e.total
                or sum(v for k, v in ledger.items() if k not in ("", "#", key)) + e.amount > e.total
            ):
                raise HTTPException(409, "unpaid or excessive refund")
            db.execute(
                "INSERT OR IGNORE INTO journal VALUES(?,?,?,?,?)",
                (e.trade, key, e.amount, datetime.now(UTC).isoformat(), int(e.delayed)),
            )
        if kind == "capture" and not e.delayed:
            body = json.dumps(
                dict(
                    out_trade_no=e.trade,
                    trade_no="SBX" + e.trade,
                    amount_micros=e.amount,
                    paid=True,
                )
            ).encode()
            signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                try:
                    response = await client.post(
                        callback,
                        content=body,
                        headers={
                            "X-Sandbox-Signature": signature,
                            "Content-Type": "application/json",
                        },
                    )
                    if response.status_code != 200 or response.text != "success":
                        raise HTTPException(502, "payment not acknowledged")
                except httpx.HTTPError as exc:
                    raise HTTPException(502, "notification unavailable") from exc
        return {"ok": True}

    @app.get("/journal")
    def journal(trade: str = "", start: str = "", end: str = "") -> list[dict[str, Any]]:
        with closing(sqlite3.connect(path)) as db:
            db.row_factory = sqlite3.Row
            if trade:
                rows = db.execute("SELECT * FROM journal WHERE trade=? AND ref=''", (trade,))
            elif start and end:
                rows = db.execute(
                    "SELECT * FROM journal WHERE ref!='#' AND captured>=? AND captured<? "
                    "ORDER BY captured DESC",
                    (start, end),
                )
            else:
                raise HTTPException(422)
            return [dict(row) for row in rows]

    @app.get("/health")
    def health() -> dict[str, int]:
        with closing(sqlite3.connect(path)) as db:
            return {
                "payments": db.execute("SELECT count(*) FROM journal WHERE ref=''").fetchone()[0],
                "refunds": db.execute(
                    "SELECT count(*) FROM journal WHERE ref NOT IN ('','#')"
                ).fetchone()[0],
                "invoices": db.execute("SELECT count(*) FROM invoices").fetchone()[0],
            }

    return app
